from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from ..policy import expense_scope
from .policy import require_session

GM_GROUP = 'reap_service_19.group_gm_general_manager'
DECISION = object()
STAGES = [('submitted', 'DM Approve'), ('gm_approve', 'GM Approve'),
          ('transferred', 'Transferred'), ('approved',)]


class ExpenseGM(models.Model):
    _inherit = 'res.users'

    x_gm_company_id = fields.Many2one(
        'res.company', string='GM Company', copy=False, domain="[('id', 'in', company_ids)]",
        groups='base.group_system',
    )
    x_gm_group_id = fields.Integer(compute='_compute_gm_group', groups='base.group_system')

    def _compute_gm_group(self):
        self.x_gm_group_id = self.env.ref(GM_GROUP).id

    @api.constrains('company_ids', 'x_gm_company_id')
    def _check_gm_company(self):
        for user in self.sudo():
            if user.x_gm_company_id and user.x_gm_company_id not in user.company_ids:
                raise ValidationError(_('Select a GM Company from the allowed companies.'))


def expense_review(env):
    return any(env.user.has_group(group) for group in (
        'hr.group_hr_manager', 'account.group_account_user',
    ))


class Expense(models.Model):
    _inherit = 'hr.expense'

    state = fields.Selection(selection_add=STAGES, ondelete={
        'gm_approve': 'set default', 'transferred': 'set default',
    })
    approval_state = fields.Selection(selection_add=STAGES)
    company_id = fields.Many2one(domain=lambda self: [('id', 'in', self.env.user.company_ids.ids)])
    # Keep the native company aligned with the employee until the DM hands off.
    destination_company_id = fields.Many2one(
        'res.company', string='Receiving Company', tracking=True, copy=False,
        domain=lambda self: [('id', 'in', self.env.user.company_ids.ids)],
        compute='_compute_destination_company', store=True, readonly=False, precompute=True,
    )
    source_expense_id = fields.Many2one('hr.expense', readonly=True, copy=False, ondelete='restrict')
    transferred_expense_id = fields.Many2one('hr.expense', readonly=True, copy=False, ondelete='restrict')
    dm_approved_by = fields.Many2one('res.users', readonly=True, copy=False, tracking=True)
    # Capture the original employee's override before any company transfer.
    assigned_second_approver_id = fields.Many2one(
        'res.users', readonly=True, copy=False, ondelete='restrict',
    )
    _unique_transfer = models.Constraint('UNIQUE(source_expense_id)', 'This expense was already transferred.')

    @api.depends('company_id')
    def _compute_destination_company(self):
        for rec in self:
            rec.destination_company_id = rec.company_id

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        if 'destination_company_id' in fields_list:
            vals.setdefault('destination_company_id', vals.get('company_id') or self.env.company.id)
        return vals

    @api.constrains('destination_company_id')
    def _check_destination_company(self):
        if not self.env.su and any(r.destination_company_id and r.destination_company_id not in
                                   self.env.user.company_ids for r in self):
            raise ValidationError(_('Select a company you have access to.'))

    def _company_gms(self):
        self.ensure_one()
        company = self.destination_company_id or self.company_id
        return self.env['res.users'].sudo().search([
            ('active', '=', True), ('share', '=', False),
            ('all_group_ids', 'in', self.env.ref(GM_GROUP).ids),
            ('x_gm_company_id', '=', company.id), ('company_ids', 'in', company.ids),
        ])

    reap_can_submit = fields.Boolean(compute='_compute_reap_can_submit')

    @api.depends_context('uid')
    @api.depends('employee_id.user_id', 'state')
    def _compute_reap_can_submit(self):
        for expense in self:
            expense.reap_can_submit = (
                expense.state == 'draft' and expense.employee_id.sudo().user_id.id == self.env.uid
            )

    def _scope(self):
        self.ensure_one()
        emp = self.employee_id.sudo()
        return expense_scope(emp.user_id.id == self.env.uid, emp.department_id.manager_id.user_id.id == self.env.uid,
                             False, self.state, approver=emp.expense_manager_id.id == self.env.uid,
                             creator=not self._origin or self._origin.create_uid.id == self.env.uid)

    def _get_default_responsible_for_approval(self):
        self.ensure_one()
        # The employee's Expense approver (HR Settings tab) approves the expense.
        return self.employee_id.sudo().expense_manager_id.with_env(self.env)

    def _can_be_autovalidated(self):
        self.ensure_one()
        # The assigned requester must still submit and approve in separate steps.
        if self.manager_id and self.manager_id == self.employee_id.sudo().user_id:
            return False
        standard_check = getattr(super(), '_can_be_autovalidated', None)
        if standard_check:
            return standard_check()
        # Earlier Odoo 19 builds inline this condition in action_submit.
        return not self.manager_id and not self.employee_id.expense_manager_id

    @api.depends_context('uid')
    @api.depends('create_uid', 'state')
    def _compute_is_editable(self):
        for expense in self:
            expense.is_editable = expense._scope()['edit']

    @api.depends_context('uid')
    @api.depends('employee_id.user_id', 'state', 'company_id', 'employee_id.expense_manager_id',
                 'assigned_second_approver_id')
    def _compute_can_approve(self):
        for expense in self:
            expense.can_approve = expense._may_approve()

    def _may_approve(self):
        if self.company_id not in self.env.companies:
            return False
        if self.state == 'gm_approve':
            if self.assigned_second_approver_id:
                return self.assigned_second_approver_id.id == self.env.uid
            return (self.env.user.has_group(GM_GROUP)
                    and self.env.user.sudo().x_gm_company_id == self.company_id)
        return (self.state == 'submitted'
                and self._get_default_responsible_for_approval().id == self.env.uid)

    def _get_cannot_approve_reason(self):
        return {rec.id: False if rec._may_approve() else "Only the responsible approver can approve."
                for rec in self}

    def _check_can_approve(self):
        if self.env.context.get('_expense_decision') is DECISION:
            return
        if any(not rec._may_approve() for rec in self):
            raise AccessError("Only the responsible approver can approve this expense.")

    def _check_can_refuse(self):
        self._check_can_approve()

    @api.model_create_multi
    def create(self, vals_list):
        vals_list = [dict(vals) for vals in vals_list]
        for vals in vals_list:
            vals.setdefault('destination_company_id', vals.get('company_id') or self.env.company.id)
        if not self.env.su:
            require_session(self.env)
            for vals in vals_list:
                if any(vals.get(k) for k in ('source_expense_id', 'transferred_expense_id', 'dm_approved_by')):
                    raise AccessError(_('Use DM approval to transfer expenses.'))
                if vals.get('company_id'):
                    employee = (self.env['hr.employee'].sudo().browse(vals['employee_id'])
                                if vals.get('employee_id') else self.env.user.employee_id.sudo())
                    if employee.user_id == self.env.user:
                        vals['company_id'] = employee.company_id.id
                if vals.get('approval_state') or vals.get('state', 'draft') != 'draft' or vals.get('account_move_id'):
                    raise AccessError('Create a draft expense first.')
        records = super().create(vals_list)
        if not self.env.su and any(rec.state != 'draft' or rec.source_expense_id or rec.transferred_expense_id
                                  or rec.dm_approved_by or rec.assigned_second_approver_id
                                  or rec.employee_id.sudo().user_id.id != self.env.uid
                                  for rec in records):
            raise AccessError('Create expenses only for your own employee.')
        return records

    def action_submit(self):
        require_session(self.env)
        self_review = False
        for rec in self:
            if not rec.reap_can_submit:
                raise AccessError('Only your own drafts can be submitted.')
            manager = rec._get_default_responsible_for_approval().sudo()
            if not manager or not manager.active or manager.share or rec.company_id not in manager.company_ids:
                raise UserError('Set an Expense approver on the employee: an active internal user in the expense company.')
            if manager.id == self.env.uid:
                self_review = True
            rec.sudo().manager_id = manager.id
        result = None
        for company, expenses in self.grouped('company_id').items():
            result = super(Expense, expenses.with_company(company)).action_submit()
        if self_review:
            # Odoo schedules the activity but skips email to the submitting user.
            self.env.user._bus_send('simple_notification', {
                'title': self.env._('Expense approval'),
                'message': self.env._('Your submitted expense is waiting for your approval.'),
                'type': 'info',
            })
        return result

    def action_approve(self):
        if any(not rec.can_approve for rec in self):
            raise AccessError("Only the responsible approver can approve a submitted expense.")
        for rec in self:
            rec._validate_distribution(account=rec.account_id.id, product=rec.product_id.id,
                                       business_domain='expense', company_id=rec.company_id.id)
        duplicates = self.duplicate_expense_ids._filtered_access('read').filtered(
            lambda rec: rec.state in ('submitted', 'gm_approve', 'approved', 'posted', 'paid', 'in_payment')
        )
        if duplicates:
            result = self.env['ir.actions.act_window']._for_xml_id('hr_expense.hr_expense_approve_duplicate_action')
            result['context'] = {'default_expense_ids': duplicates.ids, 'default_review_ids': self.ids}
            return result
        self._do_approve()

    def _lock_review(self):
        require_session(self.env)
        self.check_access('read')
        if self:
            self.env.cr.execute('SELECT id FROM hr_expense WHERE id IN %s ORDER BY id FOR UPDATE',
                                [tuple(self.ids)])
            self.invalidate_recordset()
        self._check_can_approve()
        if any(rec.transferred_expense_id or rec.account_move_id for rec in self.sudo()):
            raise UserError(_('This expense has already been transferred or posted.'))

    def _transfer_to_company(self, company):
        self.ensure_one()
        source = self.sudo()
        owner = source.employee_id.user_id
        employee = self.env['hr.employee'].sudo().search([
            ('user_id', '=', owner.id), ('company_id', '=', company.id),
        ], limit=1) if owner else False
        if not employee:
            raise UserError(_('Link the requester to an active employee in %s before DM approval.',
                              company.display_name))
        # Recompute taxes, expense account, analytics and payment method in the receiving company.
        target = self.env['hr.expense'].sudo().with_context(
            {}, allowed_company_ids=[company.id], lang=self.env.lang,
        ).create({
            'source_expense_id': self.id, 'employee_id': employee.id,
            'company_id': company.id, 'destination_company_id': company.id,
            'name': source.name, 'description': source.description, 'date': source.date,
            'product_id': source.product_id.id, 'quantity': source.quantity,
            'currency_id': source.currency_id.id, 'total_amount_currency': source.total_amount_currency,
            'payment_mode': source.payment_mode, 'vendor_id': source.vendor_id.id,
        })
        if target.payment_mode == 'company_account' and not target.payment_method_line_id:
            raise UserError(_('Configure a company expense payment method in %s.', company.display_name))
        if (target.currency_id != source.currency_id or
                source.currency_id.compare_amounts(target.total_amount_currency, source.total_amount_currency)):
            raise UserError(_('The destination expense amount differs from the original. Check the category and taxes.'))
        for receipt in source.attachment_ids:
            copied = receipt.with_company(company).copy({
                'res_model': self._name, 'res_id': target.id, 'company_id': company.id,
            })
            if receipt == source.message_main_attachment_id:
                target._message_set_main_attachment_id(copied, force=True)
        source.write({'approval_state': 'transferred', 'transferred_expense_id': target.id,
                      'dm_approved_by': self.env.uid})
        return target

    def _do_approve(self, check=True):
        self._lock_review()
        for rec in self:
            if rec.state == 'gm_approve':
                approved = rec.sudo().with_context(_expense_decision=DECISION)
                approved.write({'approval_state': 'approved', 'manager_id': self.env.uid,
                                'approval_date': fields.Date.context_today(rec)})
                approved.update_activities_and_mails()
                continue
            company = rec.destination_company_id or rec.company_id
            second = rec.employee_id.sudo().second_approver_id
            if second and (not second.active or second.share or company not in second.company_ids):
                raise UserError(_('The Expenses Second Approver must be an active internal user with access to %s.',
                                  company.display_name))
            reviewers = second or rec._company_gms()
            if not reviewers:
                raise UserError(_('Assign an active GM General Manager with GM Company set to %s.',
                                  company.display_name))
            rec.sudo().activity_feedback(['hr_expense.mail_act_expense_approval'], feedback=_('DM approved.'))
            target = rec.sudo()
            if company != rec.employee_id.sudo().company_id:
                target = rec._transfer_to_company(company)
            target.write({'approval_state': 'gm_approve', 'dm_approved_by': self.env.uid,
                          'assigned_second_approver_id': second.id,
                          'manager_id': reviewers[0].id})
            for reviewer in reviewers:
                target.activity_schedule('hr_expense.mail_act_expense_approval', user_id=reviewer.id,
                                         summary=_('GM approval required for %s', target.name))
            target.message_post(body=_('DM approved. Waiting for GM approval in %s.', company.display_name),
                                partner_ids=reviewers.partner_id.ids)

    def _do_refuse(self, reason):
        self._lock_review()
        review = self.sudo().with_context(_expense_decision=DECISION)
        review.write({'manager_id': self.env.uid})
        return super(Expense, review)._do_refuse(reason)

    @api.depends('state', 'source_expense_id', 'transferred_expense_id')
    def _compute_can_reset(self):
        super()._compute_can_reset()
        for rec in self:
            if rec.transferred_expense_id or rec.state == 'gm_approve':
                rec.can_reset = False

    def _do_reset_approval(self):
        if any(r.transferred_expense_id or r.state == 'gm_approve' for r in self):
            raise UserError(_('A transferred original or pending GM review cannot be reset.'))
        super()._do_reset_approval()
        self.sudo().write({'dm_approved_by': False, 'assigned_second_approver_id': False})

    def _check_can_create_move(self):
        if any(rec.transferred_expense_id for rec in self):
            raise UserError(_('Post the receiving expense instead of the transferred original.'))
        return super()._check_can_create_move()

    def attach_document(self, **kwargs):
        if any(not r._scope()['edit'] for r in self):
            raise AccessError(_('Only the creator can attach receipts to a draft expense.'))
        return super().attach_document(**kwargs)

    def write(self, vals):
        if not self.env.su:
            require_session(self.env)
            if 'company_id' in vals:
                vals = dict(vals)
                vals['destination_company_id'] = vals.pop('company_id')
            if 'destination_company_id' in vals and not vals['destination_company_id']:
                raise ValidationError(_('Select a receiving company.'))
            if {'source_expense_id', 'transferred_expense_id', 'dm_approved_by',
                    'assigned_second_approver_id'} & vals.keys():
                raise AccessError(_('Use DM approval to transfer expenses.'))
            for rec in self:
                if rec.transferred_expense_id:
                    raise AccessError(_('The original expense is read-only after transfer.'))
                if 'destination_company_id' in vals and (rec.state != 'draft' or rec.source_expense_id):
                    raise AccessError(_('The receiving company is fixed after submission.'))
                if vals.get('account_move_id') and rec.state != 'approved':
                    raise AccessError(_('GM approval is required before posting.'))
                decision = vals.get('approval_state')
                if decision in ('approved', 'refused'):
                    raise AccessError(_('Use the Approve or Refuse button.'))
                elif decision == 'submitted':
                    if (not rec.reap_can_submit or not rec.manager_id
                            or rec.manager_id != rec._get_default_responsible_for_approval()
                            or set(vals) != {'approval_state'}):
                        raise AccessError('Use Submit to route the expense to the responsible approver.')
                elif set(vals) == {'account_move_id'}:
                    if not self.env.user.has_group('account.group_account_invoice'):
                        raise AccessError('Accounting access required.')
                elif (not rec._scope()['edit'] or {'state', 'approval_state', 'approval_date', 'account_move_id'} & vals.keys()
                      or ('employee_id' in vals and vals['employee_id'] != rec.employee_id.id)
                      or ('manager_id' in vals and vals['manager_id'] != rec._get_default_responsible_for_approval().id)):
                    raise AccessError(_('Only the expense creator can edit this record, and only while it is in Draft.'))
        return super().write(vals)

    def unlink(self):
        if not self.env.su:
            require_session(self.env)
            if any(not rec._scope()['delete'] for rec in self):
                raise AccessError('Only the department manager can delete a draft expense.')
        return super().unlink()


class ExpenseDuplicateReview(models.TransientModel):
    _inherit = 'hr.expense.approve.duplicate'

    review_ids = fields.Many2many('hr.expense', 'reap_expense_review_rel', readonly=True)

    def action_approve(self):
        self.ensure_one()
        if not self.review_ids:
            return super().action_approve()
        self.review_ids._do_approve()
        return {'type': 'ir.actions.act_window_close'}

    def action_refuse(self):
        self.ensure_one()
        if not self.review_ids:
            return super().action_refuse()
        self.review_ids._do_refuse(_('Duplicate Expense'))
        return {'type': 'ir.actions.act_window_close'}
