from contextvars import ContextVar

from lxml import etree
from odoo import _, api, fields, models, Command, SUPERUSER_ID
from odoo.exceptions import AccessError, UserError
from .policy import (PREFIX, audit, challenge, controller, internal, department_reader, payroll_companies,
                     controller_companies, profile, require_editor, require_session, static_employee_admin, trusted)

SENSITIVE = {'wage', 'hourly_wage', 'contract_wage', 'monthly_wage', 'salary_attachment_ids',
             'salary_attachment_count', 'payslip_count', 'payslip_ids', 'payroll_properties',
             'l10n_eg_housing_allowance', 'l10n_eg_transportation_allowance', 'l10n_eg_other_allowances',
             'l10n_eg_social_insurance_reference', 'rs_kpi_amount', 'rs_staff_transportation',
             'social_insurance_minimum_amount', 'social_insurance_maximum_amount'}
FINANCIAL_NAMES = SENSITIVE | {
    'advance_limit', 'slip_ids', 'structure_type_id', 'schedule_pay', 'hourly_cost',
    'timesheet_cost', 'mobile_invoice', 'internet_invoice', 'reap_show_salary',
    'rs_employee_fund', 'action_configure_employee_inputs', 'contract_template_id',
}
FINANCIAL_TERMS = ('wage', 'salary', 'payslip', 'payroll', 'allowance', 'loan', 'bank_account',
                   'insurance_share', 'social_insurance', 'rs_kpi', 'rs_axa', 'fellowship',
                   'tax_regime', 'exemption', 'remuneration', 'bonus', 'commission')
LOCKED_LINKS = {'active', 'company_id', 'user_id', 'employee_id', 'version_id', 'version_ids',
                'current_version_id', 'resource_id', 'departure_date', 'departure_reason_id',
                'departure_description', 'date_version'}


def financial_field(name, field=None):
    return (name in FINANCIAL_NAMES or any(term in name for term in FINANCIAL_TERMS)
            or getattr(field, 'type', None) == 'monetary')


def check_employee_edit(records, vals):
    if trusted(records.env) or not static_employee_admin(records.env):
        require_editor(records.env)
        return
    if LOCKED_LINKS.intersection(vals) or any(
            financial_field(name, records._fields.get(name)) for name in vals):
        raise AccessError('Only nonfinancial employee details can be edited.')
    if records._name == 'hr.version' and any(not version.employee_id for version in records):
        raise AccessError('Contract templates cannot be changed with this role.')


REASONS = [('termination', 'Termination'), ('expiry', 'Contract Expiry'),
           ('resignation', 'Resignation'), ('death', 'Death'), ('delete', 'Permanent Deletion')]


def readonly_view(result, view_type, editable):
    if view_type in ('form', 'list', 'kanban'):
        arch = etree.fromstring(result['arch'])
        if not editable:
            arch.set('create', '0')
            arch.set('edit', '0')
            arch.set('duplicate', '0')
            arch.set('import', '0')
        if not editable or result.get('model') == 'hr.employee':
            arch.set('delete', '0')
        return dict(result, arch=etree.tostring(arch, encoding='unicode'))
    return result


def protect_salary(records, names, rows):
    if records.env.su or not records or not SENSITIVE.intersection(names):
        return rows
    allowed = payroll_companies(records.env)
    for row in rows:
        rec = records.browse(row['id'])
        if rec.sudo().company_id.id not in allowed:
            for key in SENSITIVE.intersection(row):
                row[key] = [] if isinstance(row[key], list) else False
    return rows


def protect_export(records, names):
    if any(SENSITIVE.intersection(path.split('/')) for path in names):
        if set(records.sudo().company_id.ids) - set(payroll_companies(records.env)):
            raise AccessError('Salary export is restricted to authorized payroll companies.')


class EmployeeProfileAccess:
    """Allow employee name pickers without granting access to profile data."""
    __slots__ = ()

    def _has_field_access(self, field, operation):
        if not self.env.su and financial_field(field.name, field) and self._restricted_finances():
            return False
        return super()._has_field_access(field, operation)

    def _department_directory(self):
        return department_reader(self.env)

    def _restricted_finances(self):
        return not self.env.su and (static_employee_admin(self.env) or self._department_directory())

    def _check_employee_profile(self, names=None):
        if self.env.su or not self.env.registry.ready or trusted(self.env):
            return
        if names is not None and set(names) <= {'id', 'display_name', 'name'}:
            return
        if static_employee_admin(self.env) or self._department_directory():
            return
        if not profile(self.env):
            raise AccessError('Employee profiles are restricted to authorized HR users.')
        require_session(self.env)

    @api.model
    def get_view(self, view_id=None, view_type='form', **options):
        if (view_type in ('list', 'search') and not self.env.su and not profile(self.env)
                and not static_employee_admin(self.env)
                and (not self._department_directory()
                     or (self._name == 'hr.employee' and not self.browse().has_access('read')))):
            # Search More dialogs need a list and a search view.
            arch = ('<search><field name="display_name"/></search>' if view_type == 'search'
                    else '<list create="0" edit="0" delete="0" import="0" export_xlsx="0">'
                         '<field name="display_name"/></list>')
            return {'arch': arch, 'model': self._name, 'id': False,
                    'models': {self._name: ('id', 'display_name')}}
        self._check_employee_profile()
        result = super().get_view(view_id, view_type, **options)
        if (self._restricted_finances() and (self._name == 'hr.employee' or self._department_directory())
                and view_type in ('form', 'list', 'kanban', 'search')):
            arch = etree.fromstring(result['arch'])
            if view_type != 'search':
                arch.attrib.update({'create': '0', 'delete': '0', 'duplicate': '0', 'import': '0',
                                    'edit': '1' if static_employee_admin(self.env) else '0'})
            for node in arch.xpath(
                    "//page[@name='payroll_information' or @name='salary_attachment' or "
                    "@name='salary_adjustment' or @name='contract_content'] | "
                    "//group[@name='loan_settings'] | "
                    "//button[@name='action_open_allocation_wizard'] | "
                    "//div[contains(@invisible, 'bank_account')]"):
                node.getparent().remove(node)
            for node in arch.xpath('//field[@name] | //label[@for] | //button[@name] | //filter[@name]'):
                name = node.get('name') or node.get('for') or ''
                if financial_field(name, self._fields.get(name)):
                    node.getparent().remove(node)
                elif node.tag == 'field' and name in LOCKED_LINKS:
                    node.set('readonly', '1')
            return dict(result, arch=etree.tostring(arch, encoding='unicode'))
        return result

    def _read_format(self, fnames, load='_classic_read'):
        self._check_employee_profile(fnames)
        if self._restricted_finances() and any(
                financial_field(name, self._fields.get(name)) for name in fnames):
            raise AccessError('Employee financial details are restricted.')
        return super()._read_format(fnames, load)

    def _export_rows(self, fields, *, _is_toplevel_call=True):
        if self._restricted_finances() and any(
                financial_field(name, self._fields.get(name)) for path in fields for name in path):
            raise AccessError('Employee financial details cannot be exported.')
        if _is_toplevel_call or any(path not in (['id'], ['name'], ['display_name']) for path in fields):
            self._check_employee_profile()
        return super()._export_rows(fields, _is_toplevel_call=_is_toplevel_call)

    @api.model
    def formatted_read_grouping_sets(self, *args, **kwargs):
        self._check_employee_profile()
        return super().formatted_read_grouping_sets(*args, **kwargs)

    @api.model
    def formatted_read_group(self, *args, **kwargs):
        self._check_employee_profile()
        return super().formatted_read_group(*args, **kwargs)


class PublicEmployee(EmployeeProfileAccess, models.Model):
    _inherit = 'hr.employee.public'

    reap_private_phone = fields.Char('Phone', compute='_compute_manager_personal')
    reap_private_email = fields.Char('Email', compute='_compute_manager_personal')
    reap_address = fields.Char('Home Address', compute='_compute_manager_personal')
    reap_legal_name = fields.Char('Legal Name', compute='_compute_manager_personal')
    reap_birthday = fields.Date('Date of Birth', compute='_compute_manager_personal')
    reap_place_of_birth = fields.Char('Place of Birth', compute='_compute_manager_personal')
    reap_country_of_birth = fields.Char('Country of Birth', compute='_compute_manager_personal')
    reap_sex = fields.Char('Gender', compute='_compute_manager_personal')
    reap_country_id = fields.Char('Nationality', compute='_compute_manager_personal')
    reap_identification_id = fields.Char('Identification No.', compute='_compute_manager_personal')
    reap_passport_id = fields.Char('Passport No.', compute='_compute_manager_personal')
    reap_marital = fields.Char('Marital Status', compute='_compute_manager_personal')
    reap_spouse_complete_name = fields.Char('Spouse Name', compute='_compute_manager_personal')
    reap_spouse_birthdate = fields.Date('Spouse Birthdate', compute='_compute_manager_personal')
    reap_children = fields.Integer('Dependent Children', compute='_compute_manager_personal')
    reap_emergency_contact = fields.Char('Contact', compute='_compute_manager_personal')
    reap_emergency_phone = fields.Char('Phone', compute='_compute_manager_personal')
    reap_certificate = fields.Char('Certificate Level', compute='_compute_manager_personal')
    reap_study_field = fields.Char('Field of Study', compute='_compute_manager_personal')
    reap_study_school = fields.Char('School', compute='_compute_manager_personal')

    @api.depends_context('uid', 'company', 'lang')
    def _compute_manager_personal(self):
        # Check the public record rules before reading the fixed set of private fields.
        if self.env.su or not self._department_directory():
            for row in self:
                for name, field in self._fields.items():
                    if field.compute == '_compute_manager_personal':
                        row[name] = False
            return
        self.check_access('read')
        employees = self.env['hr.employee'].sudo().with_context({}, lang=self.env.lang).browse(self.ids)
        for row, employee in zip(self, employees):
            version = employee.current_version_id
            row.reap_address = ', '.join(filter(None, (
                version.private_street, version.private_street2, version.private_city,
                version.private_state_id.name, version.private_zip, version.private_country_id.name,
            )))
            row.reap_private_phone = employee.private_phone
            row.reap_private_email = employee.private_email
            row.reap_legal_name = employee.legal_name
            row.reap_birthday = employee.birthday
            row.reap_place_of_birth = employee.place_of_birth
            row.reap_country_of_birth = employee.country_of_birth.name
            row.reap_sex = dict(version._fields['sex']._description_selection(self.env)).get(version.sex)
            row.reap_country_id = version.country_id.name
            row.reap_identification_id = version.identification_id
            row.reap_passport_id = version.passport_id
            row.reap_marital = dict(version._fields['marital']._description_selection(self.env)).get(version.marital)
            row.reap_spouse_complete_name = version.spouse_complete_name
            row.reap_spouse_birthdate = version.spouse_birthdate
            row.reap_children = version.children
            row.reap_emergency_contact = employee.emergency_contact
            row.reap_emergency_phone = employee.emergency_phone
            row.reap_certificate = dict(employee._fields['certificate']._description_selection(self.env)).get(employee.certificate)
            row.reap_study_field = employee.study_field
            row.reap_study_school = employee.study_school

    @api.model
    def get_view(self, view_id=None, view_type='form', **options):
        result = super().get_view(view_id, view_type, **options)
        if view_type == 'form' and not self._department_directory():
            arch = etree.fromstring(result['arch'])
            for page in arch.xpath("//page[@name='reap_manager_personal']"):
                page.getparent().remove(page)
            return dict(result, arch=etree.tostring(arch, encoding='unicode'))
        return result


_user_sync = ContextVar('reap_hr_user_sync', default=None)
_USER_SYNC_FIELDS = {
    'name': 'name', 'email': 'work_email', 'image_1920': 'image_1920', 'tz': 'tz',
    'work_email': 'work_email', 'phone': 'work_phone', 'work_phone': 'work_phone',
    'mobile': 'mobile_phone', 'mobile_phone': 'mobile_phone',
    'work_location_id': 'work_location_id',
    **{f'{day}_location_id': f'{day}_location_id' for day in
       ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday')},
}


def _check_controller_identity(records, vals):
    """Protect the same identity through Users and its delegated Contacts fields."""
    users = records._name == 'res.users'
    keys = ({'login', 'name', 'email', 'partner_id'} if users else {'name', 'email'}) & vals.keys()
    if not keys or not records or not records.env.registry.ready:
        return
    env = records.env
    group = env.ref(PREFIX + 'group_controller')
    # Elevate only the membership lookup. The actor remains the original user,
    # including when Odoo syncs a contact with sudo().
    protected = env['res.users'].sudo().with_context(active_test=False).search([
        ('id' if users else 'partner_id', 'in', records.ids),
        ('id', '!=', env.uid),
        ('all_group_ids', 'in', [group.id]),
    ])
    for user in protected:
        for key in keys:
            current = user.partner_id.id if key == 'partner_id' else user[key]
            if (vals[key] or False) != (current or False):
                raise AccessError(_(
                    'Only the HR Security Controller who owns this account can change '
                    'its login, email or name.'
                ))


class ControllerContact(models.Model):
    _inherit = 'res.partner'

    def write(self, vals):
        _check_controller_identity(self, vals)
        return super().write(vals)


class EmployeeUserSync(models.Model):
    _inherit = 'res.users'

    def write(self, vals):
        _check_controller_identity(self, vals)
        # Login and password stay on res.users. Only track linked profile values.
        expected = {}
        for source, target in _USER_SYNC_FIELDS.items():
            if source in vals:
                expected.setdefault(target, []).append(vals[source])
        if not expected:
            return super().write(vals)
        token = _user_sync.set((self.env.cr, frozenset(self.ids), expected))
        try:
            return super().write(vals)
        finally:
            _user_sync.reset(token)


class Employee(EmployeeProfileAccess, models.Model):
    _inherit = 'hr.employee'

    @api.model
    def get_views(self, views, options=None):
        if (not self.env.su and not profile(self.env) and not static_employee_admin(self.env)
                and not (self._department_directory() and self.browse().has_access('read'))):
            # Avoid redirecting name-only searches to the public employee directory.
            result = {}
            for view_id, kind in views:
                view = self.get_view(view_id, kind)
                view.pop('models', None)
                result[kind] = view
            names = self.fields_get(['id', 'display_name'], attributes=self._get_view_field_attributes())
            return {'views': result, 'models': {self._name: {'fields': names}}}
        return super().get_views(views, options)

    reap_show_salary = fields.Boolean(compute='_compute_reap_show_salary')

    @api.depends('company_id')
    @api.depends_context('uid', 'company')
    def _compute_reap_show_salary(self):
        allowed = payroll_companies(self.env)
        for employee in self:
            employee.reap_show_salary = employee.company_id.id in allowed

    @api.model
    def get_view(self, view_id=None, view_type='form', **options):
        result = super().get_view(view_id, view_type, **options)
        return readonly_view(result, view_type, bool(profile(self.env)) or static_employee_admin(self.env))

    def _read_format(self, fnames, load='_classic_read'):
        return protect_salary(self, fnames, super()._read_format(fnames, load))

    def export_data(self, fields_to_export):
        protect_export(self, fields_to_export)
        return super().export_data(fields_to_export)

    @api.model_create_multi
    def create(self, vals_list):
        require_editor(self.env)
        if not trusted(self.env) and any(not v.get('active', True) for v in vals_list):
            raise AccessError('Create an active employee first.')
        employees = super().create(vals_list)
        for employee in employees:
            audit(self.env, 'Employee created', '%s (#%s)' % (employee.name, employee.id), employee.company_id)
        return employees

    def _is_user_profile_sync(self, vals):
        scope = _user_sync.get()
        # Related fields such as work_phone use related_sudo=False. The usual
        # ORM access checks still run in super().write for those writes.
        if not scope or not vals:
            return False
        cursor, user_ids, expected = scope
        return (self.env.cr is cursor
                and all(name in expected and value in expected[name] for name, value in vals.items())
                and all(employee.user_id.id in user_ids for employee in self.sudo()))

    def write(self, vals):
        if not self._is_user_profile_sync(vals):
            check_employee_edit(self, vals)
        result = super().write(vals)
        for employee in self:
            audit(self.env, 'Employee changed', '%s (#%s) — %s' % (
                employee.name, employee.id, ', '.join(sorted(vals))), employee.company_id)
        return result

    def action_toggle_primary_bank_account_trust(self):
        if self._restricted_finances():
            raise AccessError('Bank account changes are restricted.')
        return super().action_toggle_primary_bank_account_trust()

    def action_open_payslips(self):
        if not self.env.su:
            allowed = payroll_companies(self.env)
            if not allowed or set(self.company_id.ids) - set(allowed):
                raise AccessError('Employee payslips are restricted.')
        return super().action_open_payslips()

    def action_view_employee_loans(self):
        if self._restricted_finances():
            raise AccessError('Employee loan details are restricted.')
        return super().action_view_employee_loans()

    def action_reap_print(self, kind):
        self.check_access('read')
        if not controller(self.env) or set(self.company_id.ids) - set(controller_companies(self.env)):
            raise AccessError('Contract printing is restricted to authorized controller companies.')
        return challenge(kind, self.ids, 'Print %s — %s' % (kind.upper(), ', '.join(self.mapped('name'))))

    def action_print_contract_word(self):
        return self.action_reap_print('word')


_generation_scope = ContextVar('reap_hr_work_entry_generation', default=None)
_GENERATION_FIELDS = frozenset({'last_generation_date', 'date_generated_from', 'date_generated_to'})


class Version(EmployeeProfileAccess, models.Model):
    _inherit = 'hr.version'

    def _generate_work_entries(self, date_start, date_stop, force=False):
        # Odoo switches to the superuser here, including during payslip onchange.
        # Keep this scope server-side so an RPC context cannot enable it.
        token = _generation_scope.set((self.env.cr, frozenset(self.ids)))
        try:
            return super()._generate_work_entries(date_start, date_stop, force=force)
        finally:
            _generation_scope.reset(token)

    def _read_format(self, fnames, load='_classic_read'):
        return protect_salary(self, fnames, super()._read_format(fnames, load))

    def export_data(self, fields_to_export):
        protect_export(self, fields_to_export)
        return super().export_data(fields_to_export)

    @api.model_create_multi
    def create(self, vals_list):
        require_editor(self.env)
        return super().create(vals_list)

    def write(self, vals):
        scope = _generation_scope.get()
        if (scope and self.env.su and self.env.uid == SUPERUSER_ID
                and self.env.cr is scope[0] and scope[1].issuperset(self.ids)
                and vals and _GENERATION_FIELDS.issuperset(vals)):
            return super().write(vals)
        # Main Work Location is delegated to the employee's current version.
        if (_user_sync.get() and vals.keys() == {'work_location_id'}
                and all(v.employee_id and v == v.employee_id.current_version_id for v in self.sudo())
                and self.sudo().employee_id._is_user_profile_sync(vals)):
            return super(Version, self.with_context(skip_rs_contract_template_sync=True)).write(vals)
        check_employee_edit(self, vals)
        if static_employee_admin(self.env):
            # Employee changes must not propagate into shared contract templates.
            return super(Version, self.with_context(skip_rs_contract_template_sync=True)).write(vals)
        return super().write(vals)

    def unlink(self):
        require_editor(self.env)
        return super().unlink()


class Department(models.Model):
    _inherit = 'hr.department'

    def _require_manager(self):
        if not trusted(self.env) and not controller(self.env):
            raise AccessError('Only HR security controllers can change departments.')
        require_session(self.env)

    @api.model
    def get_view(self, view_id=None, view_type='form', **options):
        return readonly_view(super().get_view(view_id, view_type, **options),
                             view_type, bool(controller(self.env)))

    @api.model_create_multi
    def create(self, vals_list):
        self._require_manager()
        return super().create(vals_list)

    def write(self, vals):
        self._require_manager()
        return super().write(vals)

    def unlink(self):
        self._require_manager()
        return super().unlink()


class EndWizard(models.TransientModel):
    _name = 'reap.hr.end.wizard'
    _description = 'Employee End'

    employee_id = fields.Many2one('hr.employee', required=True)
    reason = fields.Selection(REASONS, required=True)
    end_date = fields.Date(required=True, default=fields.Date.context_today)
    detail = fields.Text(required=True)

    def action_submit(self):
        self.ensure_one()
        self.check_access('read')
        require_editor(self.env)
        emp = self.employee_id
        emp.check_access('read')
        if not self.detail.strip() or emp.company_id not in self.env.companies:
            raise UserError('Enter a reason and select the employee company.')
        item = self.env['reap.hr.end.request'].sudo().create({
            'employee_id': emp.id, 'employee_name': emp.name, 'employee_ref': emp.id,
            'department_name': emp.department_id.name, 'company_id': emp.company_id.id,
            'requested_by': self.env.uid, 'reason': self.reason,
            'end_date': self.end_date, 'detail': self.detail,
        })
        audit(self.env, 'Employee end requested', item._label(), emp.company_id)
        if controller(self.env):
            return item.sudo(False).action_approve()
        reviewers = self.env['reap.hr.security.controller'].sudo().search(
            [('is_controller', '=', True)]).user_id
        reviewers = reviewers.filtered(lambda u: u.active and emp.company_id in u.company_ids)
        if not reviewers:
            raise UserError('No active controller can review this company.')
        for reviewer in reviewers:
            item.activity_schedule('mail.mail_activity_data_todo', user_id=reviewer.id, summary=item._label())
        return {'type': 'ir.actions.act_window_close'}


class EndRequest(models.Model):
    _name = 'reap.hr.end.request'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _description = 'Employee End Request'
    _rec_name = 'employee_name'
    _order = 'id desc'

    employee_id = fields.Many2one('hr.employee', ondelete='set null')
    employee_name = fields.Char(required=True)
    employee_ref = fields.Integer(required=True)
    department_name = fields.Char()
    company_id = fields.Many2one('res.company', required=True)
    requested_by = fields.Many2one('res.users', required=True)
    reason = fields.Selection(REASONS, required=True)
    end_date = fields.Date(required=True)
    detail = fields.Text(required=True)
    reviewed_by = fields.Many2one('res.users')
    reviewed_on = fields.Datetime()
    rejection = fields.Text()
    state = fields.Selection([('pending', 'Pending Approval'), ('approved', 'Approved'),
                              ('rejected', 'Rejected')], default='pending', tracking=True)

    def _existing_departure_reason(self):
        self.ensure_one()
        # Existing reasons can have an Arabic translation appended to the English label.
        labels = {
            'termination': ('termination', 'dismissal', 'fired'),
            'expiry': ('contract expiry', 'contract expiration'),
            'resignation': ('resignation', 'resigned'),
            'death': ('death',),
        }[self.reason]
        reasons = self.env['hr.departure.reason'].with_context(lang='en_US').search([
            ('country_id', 'in', [False, self.company_id.country_id.id]),
        ])
        for label in labels:
            matches = reasons.filtered(lambda r: r.name.strip().casefold() == label
                                       or r.name.strip().casefold().startswith(label + ' '))
            if matches:
                matches = matches.filtered('country_id') or matches
                if len(matches) == 1:
                    return matches
                break
        raise UserError('Configure one matching Departure Reason for %s.' % dict(REASONS)[self.reason])

    def _label(self):
        return '%s — %s (#%s), %s' % (dict(REASONS)[self.reason], self.employee_name,
                                       self.employee_ref, self.end_date)

    def action_approve(self):
        self.ensure_one()
        self.check_access('read')
        return challenge('approve', self.ids, self._label() + ' — ' + self.detail)

    def action_reject(self):
        self.ensure_one()
        self.check_access('read')
        return challenge('reject', self.ids, 'Reject ' + self._label())

    def _decide(self, approve, rejection, label):
        self.ensure_one()
        self.check_access('read')
        if not internal(self.env) or not controller(self.env) or self.company_id not in self.env.companies:
            raise AccessError('Controller authorization required.')
        self.env.cr.execute('SELECT id FROM reap_hr_end_request WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset()
        expected = self.action_approve() if approve else self.action_reject()
        if label != expected['params']['label']:
            raise UserError('The request changed. Review it again.')
        if self.state != 'pending':
            raise UserError('This request has already been processed.')
        if not approve and not rejection.strip():
            raise UserError('Provide a rejection reason.')
        emp = self.employee_id
        if approve:
            if not emp or emp.company_id != self.company_id:
                raise UserError('This employee no longer exists or has changed company.')
            if self.reason == 'delete':
                emp.unlink()
            else:
                if not emp.active:
                    raise UserError('The employee is already archived.')
                reason = self._existing_departure_reason()
                self.env['hr.departure.wizard'].with_context(employee_termination=True).create({
                    'employee_ids': [Command.set(emp.ids)], 'departure_date': self.end_date,
                    'departure_reason_id': reason.id, 'departure_description': self.detail,
                    'remove_related_user': False, 'set_date_end': True,
                }).action_register_departure()
        self.sudo().write({'state': 'approved' if approve else 'rejected', 'reviewed_by': self.env.uid,
                           'reviewed_on': fields.Datetime.now(), 'rejection': rejection if not approve else False})
        self.sudo().activity_feedback(['mail.mail_activity_data_todo'])
        event = ('Employee deleted' if self.reason == 'delete' else 'Employee archived') if approve else 'Request rejected'
        audit(self.env, event, '%s — %s — %s' % (self._label(), self.department_name or '',
                                                 self.detail if approve else rejection), self.company_id)
        return {'type': 'ir.actions.client', 'tag': 'reload'}
