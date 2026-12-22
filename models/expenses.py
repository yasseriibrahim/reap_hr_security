from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from ..policy import expense_scope
from .policy import require_session


def expense_review(env):
    return any(env.user.has_group(group) for group in (
        'hr.group_hr_manager', 'account.group_account_user',
    ))


class Expense(models.Model):
    _inherit = 'hr.expense'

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
                             False, self.state)

    def _get_default_responsible_for_approval(self):
        self.ensure_one()
        emp = self.employee_id.sudo()
        if emp and (emp == emp.parent_id or emp == emp.department_id.manager_id):
            return emp.user_id.with_env(self.env)
        manager = emp.parent_id.user_id
        return (manager - emp.user_id).with_env(self.env)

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
    @api.depends('employee_id', 'state', 'employee_id.department_id.manager_id')
    def _compute_is_editable(self):
        for expense in self:
            expense.is_editable = self.env.su or expense._scope()['edit']

    @api.depends_context('uid')
    @api.depends('employee_id.user_id', 'state', 'company_id', 'employee_id.parent_id.user_id',
                 'employee_id.department_id.manager_id')
    def _compute_can_approve(self):
        for expense in self:
            expense.can_approve = expense._may_approve() and expense.state == 'submitted'

    def _may_approve(self):
        return (self.company_id in self.env.companies
                and self._get_default_responsible_for_approval().id == self.env.uid)

    def _get_cannot_approve_reason(self):
        return {rec.id: False if rec._may_approve() else "Only the responsible approver can approve."
                for rec in self}

    def _check_can_approve(self):
        if any(not rec._may_approve() for rec in self):
            raise AccessError("Only the responsible approver can approve this expense.")

    def _check_can_refuse(self):
        self._check_can_approve()

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            require_session(self.env)
            for vals in vals_list:
                if vals.get('approval_state') or vals.get('state', 'draft') != 'draft' or vals.get('account_move_id'):
                    raise AccessError('Create a draft expense first.')
        records = super().create(vals_list)
        if not self.env.su and any(rec.state != 'draft' or rec.employee_id.sudo().user_id.id != self.env.uid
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
                raise UserError('Assign a direct manager with an active internal user in the expense company.')
            if manager.id == self.env.uid:
                self_review = True
            elif self.env.ref('hr_expense.group_hr_expense_team_approver') not in manager.all_group_ids:
                raise UserError('The direct manager needs Expenses access of Team Approver or higher.')
            rec.sudo().manager_id = manager.id
        result = super().action_submit()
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
        return super().action_approve()

    def write(self, vals):
        if not self.env.su:
            require_session(self.env)
            for rec in self:
                decision = vals.get('approval_state')
                if decision in ('approved', 'refused'):
                    if not rec._may_approve() or rec.state != 'submitted':
                        raise AccessError("Only the responsible approver can approve or refuse a submitted expense.")
                    if (set(vals) - {'approval_state', 'approval_date', 'manager_id'}
                            or vals.get('manager_id', self.env.uid) != self.env.uid):
                        raise AccessError('Edit the expense separately before approval.')
                elif decision == 'submitted':
                    if (not rec.reap_can_submit or not rec.manager_id
                            or rec.manager_id != rec._get_default_responsible_for_approval()
                            or set(vals) != {'approval_state'}):
                        raise AccessError('Use Submit to route the expense to the responsible approver.')
                elif set(vals) <= {'account_move_id', 'accounting_date', 'journal_id'}:
                    if not self.env.user.has_group('account.group_account_invoice'):
                        if 'account_move_id' in vals or not rec._scope()['edit']:
                            raise AccessError('Accounting access required.')
                elif (not rec._scope()['edit'] or {'state', 'approval_state', 'approval_date', 'account_move_id'} & vals.keys()
                      or ('employee_id' in vals and vals['employee_id'] != rec.employee_id.id)
                      or ('manager_id' in vals and vals['manager_id'] != rec._get_default_responsible_for_approval().id)):
                    raise AccessError('Only the owner of a draft or its department manager can edit this expense.')
            # Odoo includes manager_id on approval. Rewriting the same manager
            # would trigger its general edit check even for a read-only approver.
            if (vals.get('approval_state') in ('approved', 'refused') and 'manager_id' in vals
                    and all(rec.manager_id.id == vals['manager_id'] for rec in self)):
                vals = {key: value for key, value in vals.items() if key != 'manager_id'}
        return super().write(vals)

    def unlink(self):
        if not self.env.su:
            require_session(self.env)
            if any(not rec._scope()['delete'] for rec in self):
                raise AccessError('Only the department manager can delete a draft expense.')
        return super().unlink()
