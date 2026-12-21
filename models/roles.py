import time

from lxml import etree

from odoo import api, fields, models, Command
from odoo.http import request
from odoo.exceptions import AccessError, UserError

from .policy import PREFIX, audit, controller, internal, require_session

ROLES = {
    'hr': ('HR Manager', 'reap_service_19.group_hr_manager'),
    'standard_hr': ('Standard HR Manager', 'hr.group_hr_manager'),
    'static_employee': ('Static Employee Data Admin', PREFIX + 'group_static_employee_data_admin'),
    'payroll': ('Payroll Accountant', PREFIX + 'group_payroll_accountant'),
    'petty': ('Petty Cash Accountant', PREFIX + 'group_petty_cash'),
}
GLOBAL_HR_ROLES = ('hr', 'standard_hr', 'static_employee')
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
        raise AccessError('Change protected groups on the Access Rights tab of an existing user.')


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

    def _protected_user_roles(self):
        """Compare only the users being saved, including inherited access."""
        by_id = {self.env.ref(xid).id: key for key, (_, xid) in ROLES.items()}
        result = {}
        for user in self.sudo().with_context(active_test=False):
            groups = user.group_ids
            direct = {by_id[gid] for gid in groups.ids if gid in by_id}
            effective = {by_id[gid] for gid in groups.all_implied_ids.ids if gid in by_id}
            result[user.id] = (direct, effective)
        return result

    def _check_user_role_changes(self, before, authorized=()):
        allowed = set(authorized)
        inherited = allowed | ({'standard_hr'} if 'hr' in allowed else set())
        for uid, (direct, effective) in self._protected_user_roles().items():
            previous, previous_effective = before.get(uid, (set(), set()))
            unexpected = ((direct ^ previous) - allowed) | ((effective ^ previous_effective) - inherited)
            if unexpected:
                names = ', '.join(ROLES[key][0] for key in sorted(unexpected))
                raise AccessError(
                    'This change affects protected access (%s), directly or through an inherited '
                    'group. An HR Security controller must authorize it on an existing user.' % names)

    @api.model_create_multi
    def create(self, vals_list):
        if internal(self.env) or not self.env.registry.ready:
            return super().create(vals_list)
        if any(self._selected_ids([], vals[k]) for vals in vals_list for k in SCOPES.values() if vals.get(k)):
            raise UserError('Save the user before assigning protected companies.')
        users = super().create(vals_list)
        users._check_user_role_changes({})
        return users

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
        self.ensure_one()
        env = self.env
        current = set(self.sudo().group_ids.ids)
        selected = self._selected_ids(current, vals.get('group_ids', []))
        changes = []
        for role, (name, xid) in ROLES.items():
            gid = env.ref(xid).id
            field = SCOPES.get(role)
            if gid not in (current ^ selected) and field not in vals:
                continue
            actor = controller(env)
            if not actor or not self.active or self.share:
                raise AccessError('Only an HR Security controller may change protected access for internal users.')
            if 'company_ids' in vals:
                raise UserError('Save company changes separately from protected roles.')
            target = set(self.sudo().company_ids.ids)
            allowed = set(actor.company_ids.ids) & set(env.companies.ids)
            if role in GLOBAL_HR_ROLES and not target <= set(actor.company_ids.ids):
                raise AccessError('This global role exceeds your company scope.')
            previous = set(env['reap.hr.role.grant'].sudo().search([
                ('user_id', '=', self.id), ('role', '=', role)]).company_id.ids)
            if gid not in selected:
                desired = set()
            elif field and field in vals:
                desired = self._selected_ids(previous, vals[field])
            else:
                desired = {env.company.id}
            if field in vals and gid not in selected and gid not in current:
                if self._selected_ids(previous, vals[field]):
                    raise UserError('Select the corresponding accountant group first.')
            if gid in selected and (not desired or not desired <= target):
                raise UserError('Select companies available to the user for %s.' % name)
            if not (desired ^ previous) <= allowed or env.company.id not in allowed:
                raise AccessError('Enable the affected companies within your authorized scope first.')
            if previous != desired or gid in (current ^ selected):
                changes.append((role, previous, desired))
        return changes

    def _group_label(self, changes):
        def names(ids):
            return ', '.join('%s [%s]' % (c.name, c.id)
                             for c in self.env['res.company'].sudo().browse(sorted(ids))) or 'None'
        lines = ['%s [%s]' % (self.login, self.id)]
        for role, old, new in changes:
            scope = names(self.sudo().company_ids.ids) if role in GLOBAL_HR_ROLES else names(new)
            lines.append('%s %s (%s)' % ('Grant' if new else 'Revoke', ROLES[role][0],
                         scope if new else names(old)))
            if old and new:
                lines.append('Previously granted in %s' % names(old))
        return '\n'.join(lines)

    def reap_group_preview(self, vals):
        self.check_access('write')
        changes = self._group_plan(vals)
        return self._group_label(changes) if changes else False

    def write(self, vals):
        if internal(self.env) or not self.env.registry.ready:
            return super().write(vals)
        if 'company_ids' in vals:
            grants = self.env['reap.hr.role.grant'].sudo().search([
                ('user_id', 'in', self.ids), ('role', 'in', GLOBAL_HR_ROLES)])
            for user in grants.user_id:
                current = set(user.company_ids.ids)
                if self._selected_ids(current, vals['company_ids']) - current:
                    raise AccessError('Revoke the delegated HR role before adding a company.')
        if not ({'group_ids', 'all_group_ids', *SCOPES.values()} & vals.keys()):
            return super().write(vals)
        self.check_access('write')
        if len(self) != 1:
            before = self._protected_user_roles()
            result = super().write(vals)
            self._check_user_role_changes(before)
            return result
        self.env.cr.execute('SELECT id FROM res_users WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset(['group_ids', 'company_ids'])
        changes = self._group_plan(vals)
        before = self._protected_user_roles()
        if changes:
            require_session(self.env)
            label = self._group_label(changes)
            proof = request.session.pop('reap_group_change', {}) if request else {}
            if (proof.get('uid') != self.env.uid or proof.get('user_id') != self.id or proof.get('label') != label
                    or proof.get('companies') != self.env.companies.ids
                    or proof.get('expires', 0) < time.time()):
                raise AccessError('Verify this change on the user Access Rights tab.')
        result = super().write({k: v for k, v in vals.items() if k not in SCOPES.values()})
        self._check_user_role_changes(before, (role for role, _, _ in changes))
        if not changes:
            return result
        grants = self.env['reap.hr.role.grant'].sudo()
        for role, old, new in changes:
            if not new and self.env.ref(ROLES[role][1]) in self.sudo().all_group_ids:
                raise UserError('This role is inherited. Remove its parent group first.')
            grants.search([('user_id', '=', self.id), ('role', '=', role),
                           ('company_id', 'in', list(old - new))]).unlink()
            for cid in new - old:
                grants.create({'user_id': self.id, 'company_id': cid, 'role': role})
        self.invalidate_recordset(list(SCOPES.values()))
        audit(self.env, 'Protected group change', label + '\n' + proof['reason'])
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
