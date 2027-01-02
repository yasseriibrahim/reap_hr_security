from odoo import api, fields, models
from odoo.fields import Domain
from odoo.exceptions import AccessError
from .policy import (audit, controller, internal, department_reader, managed_departments, payroll_companies, profile,
                     controller_scope, payroll_controller, require_session, static_employee_admin)
from .roles import granted_companies
from .expenses import GM_GROUP, expense_review

PAYROLL = ('hr.payslip', 'hr.payroll.', 'hr.salary.', 'hr.rule.parameter')
ACCOUNT = {'account.move': 'is_payroll_entry', 'account.move.line': 'move_id.is_payroll_entry',
           'account.payment': 'is_payroll_payment'}
CONTRACT = 'reap_service_19.employee_report_template'


def payroll_entry_companies(env):
    """Companies whose payroll journal entries the current user may access.

    Payroll Accountants see their delegated companies. HR Security Controllers see
    their controller companies without unlocking HR Security, so the entry created
    when they validate a payslip stays readable from Accounting.
    """
    allowed = set(granted_companies(env, 'payroll'))
    row = controller(env)
    if row and env.user.has_group('reap_hr_security.group_controller'):
        allowed.update(controller_scope(env, row))
    return sorted(allowed)


class Menu(models.Model):
    _inherit = 'ir.ui.menu'

    @api.model
    def _visible_menu_ids(self, debug=False):
        visible = super()._visible_menu_ids(debug)
        if not self.env.registry.ready or payroll_controller(self.env):
            return visible
        roots = self.env.ref('hr_work_entry_enterprise.menu_hr_payroll_root', raise_if_not_found=False) or self.browse()
        menus = self.sudo().with_context(ir_ui_menu_full_list=True)
        if roots:
            visible = visible.difference(menus.search(
                [('id', 'child_of', roots.ids)]).ids)
        if profile(self.env):
            return visible
        root = self.env.ref('hr.menu_hr_root')
        keep = {root.id}
        if self.env.user.has_group('reap_hr_security.group_department_admin'):
            keep.add(self.env.ref('hr.menu_hr_department_kanban').id)
        for xmlid in ('menu_hr_loans_advances', 'menu_hr_loan_request', 'menu_hr_salary_advance'):
            keep.add(self.env.ref('reap_service_19.' + xmlid).id)
        if static_employee_admin(self.env):
            keep.add(self.env.ref('hr.menu_hr_employee_payroll').id)
        elif department_reader(self.env):
            keep.add(self.env.ref('hr.menu_hr_department_kanban').id)
            keep.add(self.env.ref('hr.menu_hr_employee').id)
        hidden = set(menus.search([('id', 'child_of', root.id)]).ids) - keep
        return visible.difference(hidden)

    def _load_menus_blacklist(self):
        blocked = super()._load_menus_blacklist()
        if self.env.registry.ready and self.env.user.has_group('reap_hr_security.group_department_admin'):
            departments = self.env.ref('hr.menu_hr_department_kanban').id
            blocked = [menu for menu in blocked if menu != departments]
        # HR officers normally get the private app instead of the public directory.
        if department_reader(self.env):
            allowed = {self.env.ref(xmlid).id for xmlid in
                       ('hr.menu_hr_employee', 'hr.menu_hr_department_kanban')}
            return [menu for menu in blocked if menu not in allowed]
        return blocked


class Rules(models.Model):
    _inherit = 'ir.rule'

    def _loan_review_companies(self):
        """Mirror the loan approval roles without extending their write rights."""
        user = self.env.user
        companies = self.env.companies.ids
        if user.has_group('account.group_account_user') or user.has_group('base.group_system'):
            return companies
        departments = self.env['hr.department'].sudo().with_context(active_test=True).search([
            ('manager_id.user_id', '=', user.id),
            ('company_id', 'in', companies + [False]),
        ])
        allowed = {(d.company_id or d.manager_id.company_id).id for d in departments}
        return sorted(allowed.intersection(companies))

    @api.model
    def _compute_domain(self, model_name, mode='read'):
        # Only Odoo's original rules are cached. Session and company scope are evaluated per request.
        base = super()._compute_domain(model_name, mode)
        if self.env.su or not self.env.registry.ready:
            return base
        env = self.env
        if mode == 'read' and model_name in ('hr.loan.request', 'hr.loan.installment'):
            owner = 'create_uid' if model_name == 'hr.loan.request' else 'loan_id.create_uid'
            scope = Domain(owner, '=', env.uid) | Domain('company_id', 'in', self._loan_review_companies())
            if env.user.has_group('hr.group_hr_manager'):
                state = 'state' if model_name == 'hr.loan.request' else 'loan_id.state'
                scope |= Domain(state, '=', 'exception')
            return base & scope
        if model_name in ('hr.employee', 'hr.employee.public', 'hr.version', 'hr.department') and static_employee_admin(env):
            return base & Domain('company_id', 'in', env.companies.ids + [False])
        if model_name in ('hr.department', 'hr.employee.public', 'hr.employee', 'hr.version') and not profile(env):
            roots = managed_departments(env)
            scope = base & Domain('company_id', 'in', env.companies.ids + [False])
            if model_name == 'hr.department':
                return scope & Domain('id', 'child_of', roots.ids) if roots else Domain.FALSE
            if roots:
                # Always use the current assignment, even when viewing an older version.
                subtree = Domain('department_id', 'child_of', roots.ids)
                if model_name == 'hr.employee.public':
                    return scope & subtree
                current = Domain('current_version_id', 'any!', subtree)
                if model_name == 'hr.employee':
                    return scope & current
                return scope & subtree & Domain('employee_id', 'any!', current)
        if model_name.startswith(PAYROLL):
            allowed = payroll_companies(env)
            if not allowed:
                return Domain.FALSE
            if 'company_id' in env[model_name]._fields:
                return base & Domain('company_id', 'in', allowed + [False])
            if model_name in ('hr.payslip.input', 'hr.payslip.worked_days'):
                return base & Domain('payslip_id.company_id', 'in', allowed)
            if env.company.id not in allowed:
                return Domain.FALSE
        if model_name in ACCOUNT:
            # Payroll entries: only Payroll Accountants (in their delegated companies)
            # and HR Security Controllers (in their controller companies).
            return base & (Domain(ACCOUNT[model_name], '=', False)
                           | Domain('company_id', 'in', payroll_entry_companies(env)))
        if model_name == 'hr.expense':
            own = Domain('employee_id.user_id', '=', env.uid)
            review = (Domain('employee_id.expense_manager_id', '=', env.uid)
                      & Domain('state', '=', 'submitted'))
            review |= Domain('dm_approved_by', '=', env.uid)
            review |= Domain('manager_id', '=', env.uid) & Domain('state', '=', 'refused')
            review |= (Domain('state', '=', 'gm_approve')
                       & Domain('assigned_second_approver_id', '=', env.uid))
            if env.user.has_group(GM_GROUP):
                review |= (Domain('company_id', '=', env.user.sudo().x_gm_company_id.id)
                           & Domain('assigned_second_approver_id', '=', False)
                           & (Domain('state', '=', 'gm_approve') | Domain('manager_id', '=', env.uid)))
            own |= review
            if not env.user.has_group('hr_expense.group_hr_expense_team_approver'):
                return base & own
            if expense_review(env):
                return base
            visible = (own
                       | Domain('employee_id.department_id.manager_id.user_id', '=', env.uid)
                       # The Expense approver sees all of their employees' expenses, drafts included.
                       | Domain('employee_id.expense_manager_id', '=', env.uid)
                       | (Domain('employee_id.parent_id.user_id', '=', env.uid)
                          & Domain('state', '!=', 'draft'))
                       | Domain('company_id', 'in', granted_companies(env, 'petty')))
            return base & visible
        if model_name in ('reap.hr.security.log', 'reap.hr.end.request'):
            require_session(env)
            if controller(env):
                return base & Domain('company_id', 'in', env.companies.ids)
            if model_name == 'reap.hr.end.request' and profile(env):
                return base & Domain('requested_by', '=', env.uid)
            return Domain.FALSE
        return base


class PayrollSlip(models.Model):
    _inherit = 'hr.payslip'

    def _create_account_move(self, values):
        for vals in values:
            vals['is_payroll_entry'] = True
        return super()._create_account_move(values)

    def _reap_employee_line_values(self):
        """Partner and analytic distribution of the payslip's employee for its journal items."""
        employee = self.employee_id.sudo()
        return employee.work_contact_id.id, employee.analytic_distribution or False

    def _prepare_line_values(self, line, account, date, debit, credit):
        vals_list = super()._prepare_line_values(line, account, date, debit, credit)
        partner, analytic = self._reap_employee_line_values()
        for vals in vals_list:
            if partner:
                vals['partner_id'] = partner
            if analytic:
                vals['analytic_distribution'] = analytic
        return vals_list

    def _get_existing_lines(self, line_ids, line, account_id, debit, credit):
        partner, analytic = self._reap_employee_line_values()
        if not analytic:
            # Standard analytic matching applies; only keep each employee's lines apart.
            return (vals for vals in super()._get_existing_lines(line_ids, line, account_id, debit, credit)
                    if not partner or vals.get('partner_id') == partner)
        name = line.name if line.salary_rule_id.split_move_lines else line.salary_rule_id.name
        return (
            vals for vals in line_ids
            if vals['name'] == name and vals['account_id'] == account_id
            and ((vals['debit'] > 0 and credit <= 0) or (vals['credit'] > 0 and debit <= 0))
            and (not partner or vals.get('partner_id') == partner)
            and vals.get('analytic_distribution') == analytic
            and self._check_debit_credit_tags(vals, line, account_id)
        )

    def export_data(self, fields_to_export):
        self.check_access('read')
        audit(self.env, 'Payslip export', str(self.ids))
        return super().export_data(fields_to_export)

    def write(self, vals):
        result = super().write(vals)
        if vals.get('move_id'):
            self.sudo().move_id.write({'is_payroll_entry': True})
        return result


class Move(models.Model):
    _inherit = 'account.move'

    is_payroll_entry = fields.Boolean(readonly=True, copy=False, index=True)

    @api.model
    def _reap_classify_existing(self):
        moves = (self.env['hr.payslip'].sudo().search([('move_id', '!=', False)]).move_id
                 | self.env['hr.payslip.run'].sudo().search([('move_id', '!=', False)]).move_id)
        while moves:
            moves.write({'is_payroll_entry': True})
            moves = self.sudo().search([('reversed_entry_id', 'in', moves.ids), ('is_payroll_entry', '=', False)])
        lines = self.sudo().search([('is_payroll_entry', '=', True)]).line_ids
        related = lines.matched_debit_ids.debit_move_id | lines.matched_credit_ids.credit_move_id
        payments = related.move_id.origin_payment_id
        payments.write({'is_payroll_payment': True})
        payments.move_id.write({'is_payroll_entry': True})

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('reversed_entry_id') and self.sudo().browse(vals['reversed_entry_id']).is_payroll_entry:
                vals['is_payroll_entry'] = True
        return super().create(vals_list)

    def write(self, vals):
        if 'is_payroll_entry' in vals and not self.env.su:
            raise AccessError('Payroll classification is managed automatically.')
        return super().write(vals)


class PaymentRegister(models.TransientModel):
    _inherit = 'account.payment.register'

    def _create_payment_vals_from_wizard(self, batch_result):
        vals = super()._create_payment_vals_from_wizard(batch_result)
        if any(batch_result['lines'].move_id.mapped('is_payroll_entry')):
            vals['is_payroll_payment'] = True
        return vals

    def _create_payment_vals_from_batch(self, batch_result):
        vals = super()._create_payment_vals_from_batch(batch_result)
        if any(batch_result['lines'].move_id.mapped('is_payroll_entry')):
            vals['is_payroll_payment'] = True
        return vals


class Payment(models.Model):
    _inherit = 'account.payment'

    is_payroll_payment = fields.Boolean(readonly=True, copy=False, index=True)

    def _generate_move_vals(self, *args, **kwargs):
        vals = super()._generate_move_vals(*args, **kwargs)
        if self.is_payroll_payment:
            vals['is_payroll_entry'] = True
        return vals

    def write(self, vals):
        if 'is_payroll_payment' in vals and not self.env.su:
            raise AccessError('Payroll classification is managed automatically.')
        return super().write(vals)


class Report(models.Model):
    _inherit = 'ir.actions.report'

    def _reap_report_access(self, report_ref, ids):
        report = self._get_report(report_ref)
        if report.report_name == CONTRACT and not internal(self.env):
            raise AccessError('Use the verified Employee Contract print action.')
        if report.model and report.model.startswith(PAYROLL):
            if not payroll_companies(self.env):
                raise AccessError('Payroll report access denied.')
            self.env[report.model].sudo(False).browse(ids or []).check_access('read')
            audit(self.env, 'Payroll report', report.report_name)

    def _render_qweb_pdf(self, report_ref, res_ids=None, data=None):
        self._reap_report_access(report_ref, res_ids)
        return super()._render_qweb_pdf(report_ref, res_ids=res_ids, data=data)

    def _render_qweb_html(self, report_ref, docids, data=None):
        self._reap_report_access(report_ref, docids)
        return super()._render_qweb_html(report_ref, docids, data=data)
