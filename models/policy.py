import time
from datetime import timedelta
from odoo import api, fields, models, Command, SUPERUSER_ID
from odoo.exceptions import AccessError, UserError
from odoo.http import request

from ..policy import (ALL_COMPANIES, CONTROLLERS, EDITOR, LOCK_SECONDS, MAX_FAILURES, company_access,
                      encode, matches, session_valid, PAYROLL_CONTROLLERS, USER_COMPANIES)

PREFIX = 'reap_hr_security.'
INTERNAL = object()


def internal(env):
    return env.context.get('_reap_capability') is INTERNAL


def trusted(env):
    return internal(env) or (env.su and env.uid == SUPERUSER_ID and (not request or not env.registry.ready))


def profile(env):
    return env['reap.hr.security.controller'].sudo().with_context(active_test=False).search([('user_id', '=', env.uid)], limit=1)


def static_employee_admin(env):
    # Existing designated editors and controllers retain their original policy.
    return (env.registry.ready and (
        env.user.has_group(PREFIX + 'group_static_employee_data_admin')
        or env.user.has_group(PREFIX + 'group_department_admin')
    ) and not profile(env))


def controller(env):
    row = profile(env)
    return row if row and row.is_controller else row.browse()


def managed_departments(env):
    return env['hr.department'].sudo().with_context(active_test=True).search([
        ('manager_id.user_id', '=', env.uid),
        ('company_id', 'in', env.companies.ids + [False]),
    ])


def department_reader(env):
    return (env.registry.ready and not profile(env) and not static_employee_admin(env)
            and env.user.has_group('base.group_user') and bool(managed_departments(env)))


def audit(env, event, detail='', company=None):
    env['reap.hr.security.log'].sudo().create({
        'actor_id': env.uid, 'event': event, 'detail': detail,
        'company_id': (company or env.company).id,
    })


def unlocked(env, touch=True):
    if not request or request.session.uid != env.uid:
        return False
    token = request.session.get('reap_hr_unlock')
    now = time.time()
    if not session_valid(token, env.uid, env.companies.ids, now):
        request.session.pop('reap_hr_unlock', None)
        return False
    if touch:
        request.session['reap_hr_unlock'] = dict(token, time=now)
    return True


def require_session(env):
    if controller(env) and not trusted(env) and not unlocked(env):
        raise AccessError('Unlock HR Security to continue.')


def controller_scope(env, row):
    user = row.user_id
    assigned = user.company_ids
    if CONTROLLERS.get(user.login.strip().casefold()) != USER_COMPANIES:
        assigned = assigned & row.company_ids
    return company_access(assigned.ids, env.companies.ids)


def controller_companies(env):
    row = controller(env)
    if not row or not unlocked(env):
        return []
    return controller_scope(env, row)


def payroll_controller(env):
    row = controller(env)
    return bool(row and row.user_id.login.strip().casefold() in PAYROLL_CONTROLLERS)


def payroll_companies(env):
    return controller_companies(env) if payroll_controller(env) else []


def require_editor(env):
    if trusted(env):
        return
    if not profile(env):
        raise AccessError('Only designated employee editors may make this change.')
    require_session(env)


def challenge(operation, ids, label):
    return {'type': 'ir.actions.client', 'tag': 'reap_hr_security.verify',
            'params': {'operation': operation, 'ids': ids, 'label': label}}


class Controller(models.Model):
    _name = 'reap.hr.security.controller'
    _description = 'Private HR identity binding'
    _rec_name = 'user_id'

    user_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    is_controller = fields.Boolean()
    all_companies = fields.Boolean(default=False, copy=False)
    company_ids = fields.Many2many('res.company')
    password_hash = fields.Char(copy=False, exportable=False)
    failed_attempts = fields.Integer(copy=False)
    locked_until = fields.Datetime(copy=False)
    _unique_user = models.Constraint('UNIQUE(user_id)', 'This account is already enrolled.')

    def _include_companies(self, companies):
        for binding in self.sudo().filtered(lambda row: row.is_controller and row.all_companies):
            user = binding.user_id
            missing = companies.sudo() - user.company_ids
            if missing:
                user.with_context(_reap_capability=INTERNAL).write({
                    'company_ids': [Command.link(cid) for cid in missing.ids],
                })
            binding.write({'company_ids': [Command.link(cid) for cid in companies.ids]})

    @api.model
    def _verify(self, password, enroll=False, confirmation=None):
        # Separate short transaction keeps failure counters even if the protected operation rolls back.
        uid = self.env.uid
        with self.env.registry.cursor() as cr:
            env = api.Environment(cr, uid, {'allowed_company_ids': self.env.companies.ids})
            row = controller(env)
            if not row:
                raise AccessError('No HR controller access.')
            cr.execute('SELECT id FROM reap_hr_security_controller WHERE id=%s FOR UPDATE', [row.id])
            now = fields.Datetime.now()
            if row.locked_until and row.locked_until > now:
                return 'Too many attempts. Try again after the 15-minute lock.'
            if enroll:
                if row.password_hash:
                    return 'This account has already enrolled.'
                try:
                    digest = encode(password, confirmation)
                except ValueError as error:
                    return str(error)
                row.write({'password_hash': digest})
                audit(env, 'Security password enrolled')
            elif not row.password_hash:
                return 'Complete enrollment first.'
            elif not matches(row.password_hash, password):
                failures = row.failed_attempts + 1
                locked = failures >= MAX_FAILURES
                row.write({'failed_attempts': 0 if locked else failures,
                           'locked_until': now + timedelta(seconds=LOCK_SECONDS) if locked else False})
                audit(env, 'Verification locked' if locked else 'Verification failed')
                return 'Verification failed. Locked for 15 minutes.' if locked else 'Incorrect security password.'
            else:
                audit(env, 'Verification successful')
            row.write({'failed_attempts': 0, 'locked_until': False})
        request.session['reap_hr_unlock'] = {
            'uid': uid, 'companies': self.env.companies.ids, 'time': time.time(),
        }
        return False


class Company(models.Model):
    _inherit = 'res.company'

    def _sync_hr_controller_companies(self):
        companies = self.filtered('active')
        if companies:
            self.env['reap.hr.security.controller'].sudo().search([
                ('is_controller', '=', True), ('all_companies', '=', True),
            ])._include_companies(companies)

    @api.model_create_multi
    def create(self, vals_list):
        companies = super().create(vals_list)
        companies._sync_hr_controller_companies()
        return companies

    def write(self, vals):
        result = super().write(vals)
        if vals.get('active'):
            self._sync_hr_controller_companies()
        return result


class SecurityLog(models.Model):
    _name = 'reap.hr.security.log'
    _description = 'HR Security Audit'
    _order = 'id desc'
    _rec_name = 'event'

    actor_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    company_id = fields.Many2one('res.company', required=True, ondelete='restrict')
    event = fields.Char(required=True)
    detail = fields.Text()


def bind_accounts(env, accounts):
    users = env['res.users'].sudo()
    companies = env['res.company'].sudo()
    bindings = env['reap.hr.security.controller'].sudo()
    for login, names in accounts.items():
        user = users.search([('login', '=ilike', login), ('share', '=', False)])
        if len(user) != 1:
            raise UserError('Expected exactly one active internal account for %s.' % login)
        scope = companies.browse()
        for name in (() if names in (ALL_COMPANIES, USER_COMPANIES) else names):
            company = companies.search([('name', '=ilike', name)])
            if len(company) != 1 or company not in user.company_ids:
                raise UserError('Check the company name and allowed companies for %s / %s.' % (login, name))
            scope |= company
        binding = bindings.search([('user_id', '=', user.id)])
        values = {'is_controller': bool(names), 'all_companies': names == ALL_COMPANIES,
                  'company_ids': [Command.set(scope.ids)]}
        if binding:
            binding.write(values)
        else:
            binding = bindings.create(dict(values, user_id=user.id))
        if names == ALL_COMPANIES:
            binding._include_companies(companies.search([('active', '=', True)]))
        group = env.ref(PREFIX + ('group_controller' if names else 'group_editor'))
        user.with_context(_reap_capability=INTERNAL).write({'group_ids': [Command.link(group.id)]})


def setup_security(env):
    bind_accounts(env, {**CONTROLLERS, EDITOR: ()})
    env['account.move']._reap_classify_existing()
    audit(env, 'HR Security installed')
