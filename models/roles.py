import time

from lxml import etree

from odoo import api, fields, models, Command
from odoo.http import request
from odoo.exceptions import AccessError

from .policy import PREFIX, audit, controller, internal

ROLES = {
    'hr': ('HR Manager', 'reap_service_19.group_hr_manager'),
    'standard_hr': ('Standard HR Manager', 'hr.group_hr_manager'),
    'static_employee': ('Static Employee Data Admin', PREFIX + 'group_static_employee_data_admin'),
    'department': ('Department Admin', PREFIX + 'group_department_admin'),
    'payroll': ('Payroll Accountant', PREFIX + 'group_payroll_accountant'),
    'petty': ('Petty Cash Accountant', PREFIX + 'group_petty_cash'),
}
SCOPES = {'payroll': 'reap_payroll_company_ids', 'petty': 'reap_petty_company_ids'}
PROTECTED = tuple(xid for _, xid in ROLES.values())


def memberships(env):
    """Snapshot the group hierarchy for changes made on res.groups itself."""
    if internal(env) or not env.registry.ready:
        return None
    result = {}
    for xid in PROTECTED:
        group = env.ref(xid, raise_if_not_found=False)
        if group:
            group = group.sudo().with_context(active_test=False)
            result[xid] = (frozenset(group.user_ids.ids), frozenset(group.all_user_ids.ids),
                           frozenset(group.all_implied_by_ids.ids))
    return result


def check_changes(env, before):
    if before is not None and memberships(env) != before:
        raise AccessError('Verify protected group changes with the HR Security password in Users > Access Rights.')


class Users(models.Model):
    _inherit = 'res.users'

    @api.model
    def get_views(self, views, options=None):
        result = super().get_views(views, options)
        form = result['views'].get('form')
        if not form or 'access_role_id' not in form['arch']:
            return result
        if 'access_role_id' in result['models'][self._name]['fields']:
            return result
        # A stale inherited Users view can outlive the optional role field.
        # Leave child models and any valid role controls untouched.
        arch = etree.fromstring(form['arch'])
        for node in arch.xpath(
            "//*[not(ancestor::field) and (self::field[@name='access_role_id'] "
            "or self::label[@for='access_role_id'])]"
        ):
            node.getparent().remove(node)
        form['arch'] = etree.tostring(arch, encoding='unicode')
        return result

    reap_payroll_company_ids = fields.Many2many(
        'res.company', string='Payroll Accountant Companies', compute='_compute_role_companies',
        readonly=False, groups=PREFIX + 'group_controller')
    reap_petty_company_ids = fields.Many2many(
        'res.company', string='Petty Cash Accountant Companies', compute='_compute_role_companies',
        readonly=False, groups=PREFIX + 'group_controller')

    def _compute_role_companies(self):
        grants = self.env['reap.hr.role.grant'].sudo().search([('user_id', 'in', self.ids)])
        for user in self:
            for role, field in SCOPES.items():
                user[field] = grants.filtered(
                    lambda g: g.user_id.id == user.id and g.role == role).company_id

    def _role_state(self, groups):
        direct = set(groups.ids)
        effective = set(groups.all_implied_ids.ids)
        state = {}
        for role, (_, xid) in ROLES.items():
            gid = self.env.ref(xid).id
            state[role] = 'direct' if gid in direct else 'inherited' if gid in effective else 'off'
        return state

    @staticmethod
    def _selected_ids(current, commands):
        ids = set(current)
        for command in commands:
            if command[0] == Command.SET:
                ids = set(command[2])
            elif command[0] == Command.CLEAR:
                ids.clear()
            elif command[0] == Command.LINK:
                ids.add(command[1])
            elif command[0] == Command.UNLINK:
                ids.discard(command[1])
            else:
                raise AccessError('Select existing groups and companies.')
        return ids

    def _group_plan(self, vals):
        """Preview the same direct and implied access changes that Save will apply."""
        env = self.env
        groups = env['res.groups'].sudo()
        current = self.sudo().group_ids if self else groups
        if 'group_ids' in vals:
            selected = groups.browse(sorted(self._selected_ids(current.ids, vals['group_ids'])))
        elif self:
            selected = current
        else:
            selected = self._default_groups()
        before = self._role_state(current)
        after = self._role_state(selected)
        changes = []
        for role, (name, _) in ROLES.items():
            field = SCOPES.get(role)
            if before[role] == after[role] and field not in vals:
                continue
            old = set(self.sudo()[field].ids) if self and field else set()
            new = set()
            if field and after[role] != 'off':
                if field in vals:
                    new = self._selected_ids(old, vals[field])
                elif old:
                    new = old
                else:
                    # Accounting access remains company-specific. Do not require the
                    # controller and recipient to have the same selected companies.
                    companies = self.sudo().company_ids.ids if self else [env.company.id]
                    target = self._selected_ids(companies, vals.get('company_ids', []))
                    default = vals.get('company_id') or (self.company_id.id if self else env.company.id)
                    new = {env.company.id if env.company.id in target else default}
            if old != new or before[role] != after[role]:
                changes.append((role, before[role], after[role], old, new))
        return changes, after

    def _group_label(self, vals, changes):
        login = vals.get('login') or (self.login if self else '')
        lines = ['%s [%s]' % (login, self.id if self else 'new')]
        for role, before, after, old, new in changes:
            lines.append('%s: %s -> %s' % (ROLES[role][0], before, after))
            if role in SCOPES:
                lines.append('Company IDs: %s -> %s' % (sorted(old), sorted(new)))
        return '\n'.join(lines)

    def reap_group_preview(self, vals):
        self.check_access('write' if self else 'create')
        changes, _ = self._group_plan(vals)
        return self._group_label(vals, changes) if changes else False

    def _verify_group_plan(self, vals):
        changes, expected = self._group_plan(vals)
        label = self._group_label(vals, changes) if changes else False
        if changes:
            proof = request.session.pop('reap_group_change', {}) if request else {}
            if (not controller(self.env) or proof.get('uid') != self.env.uid
                    or proof.get('user_id') != (self.id if self else False)
                    or proof.get('label') != label or proof.get('expires', 0) < time.time()):
                raise AccessError('An HR Security controller must verify this change with their HR Security password.')
        return changes, expected, label

    def _finish_group_plan(self, plan):
        changes, expected, label = plan
        # A nested ORM operation cannot add another role under the same verification.
        if self._role_state(self.sudo().group_ids) != expected:
            raise AccessError('Protected access changed during the save. Review the groups and verify again.')
        if not changes:
            return
        grants = self.env['reap.hr.role.grant'].sudo()
        for role, _, _, old, new in changes:
            if role not in SCOPES:
                continue
            if old - new:
                grants.search([('user_id', '=', self.id), ('role', '=', role),
                               ('company_id', 'in', list(old - new))]).unlink()
            for cid in new - old:
                grants.create({'user_id': self.id, 'company_id': cid, 'role': role})
        self.invalidate_recordset(list(SCOPES.values()))
        audit(self.env, 'Protected group change', 'User #%s\n%s' % (self.id, label))

    @api.model_create_multi
    def create(self, vals_list):
        if internal(self.env) or not self.env.registry.ready:
            return super().create(vals_list)
        plans = [self.browse()._verify_group_plan(vals) for vals in vals_list]
        users = super().create([{k: v for k, v in vals.items() if k not in SCOPES.values()}
                                for vals in vals_list])
        for user, plan in zip(users, plans):
            user._finish_group_plan(plan)
        return users

    def write(self, vals):
        if (internal(self.env) or not self.env.registry.ready
                or not ({'group_ids', 'all_group_ids', *SCOPES.values()} & vals.keys())):
            return super().write(vals)
        self.check_access('write')
        if self:
            self.env.cr.execute('SELECT id FROM res_users WHERE id IN %s ORDER BY id FOR UPDATE',
                                [tuple(self.ids)])
            self.invalidate_recordset(['group_ids', *SCOPES.values()])
        plans = [(user, user._verify_group_plan(vals)) for user in self]
        result = super().write({k: v for k, v in vals.items() if k not in SCOPES.values()})
        for user, plan in plans:
            user._finish_group_plan(plan)
        return result


class Groups(models.Model):
    _inherit = 'res.groups'

    @api.model_create_multi
    def create(self, vals_list):
        before = memberships(self.env)
        groups = super().create(vals_list)
        check_changes(self.env, before)
        return groups

    def write(self, vals):
        if not {'user_ids', 'all_user_ids', 'implied_ids', 'implied_by_ids'} & vals.keys():
            return super().write(vals)
        before = memberships(self.env)
        result = super().write(vals)
        check_changes(self.env, before)
        return result

    def unlink(self):
        before = memberships(self.env)
        result = super().unlink()
        check_changes(self.env, before)
        return result


class RoleGrant(models.Model):
    _name = 'reap.hr.role.grant'
    _description = 'Company scope of delegated HR access'

    user_id = fields.Many2one('res.users', required=True, ondelete='cascade')
    company_id = fields.Many2one('res.company', required=True, ondelete='cascade')
    role = fields.Selection([(key, val[0]) for key, val in ROLES.items()], required=True)
    _unique_grant = models.Constraint('UNIQUE(user_id,company_id,role)', 'Role already assigned.')


def granted_companies(env, role):
    if not env.user.has_group(ROLES[role][1]):
        return []
    grants = env['reap.hr.role.grant'].sudo().search([
        ('user_id', '=', env.uid), ('role', '=', role),
        ('company_id', 'in', env.companies.ids),
    ])
    return grants.company_id.ids
