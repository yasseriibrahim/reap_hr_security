from odoo import SUPERUSER_ID, api
from odoo.exceptions import UserError
from odoo.addons.reap_hr_security.models.policy import audit
from odoo.addons.reap_hr_security.policy import AHMED_LOGIN


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    binding = env['reap.hr.security.controller'].search([
        ('is_controller', '=', True), ('user_id.login', '=ilike', AHMED_LOGIN),
        ('user_id.active', '=', True), ('user_id.share', '=', False),
    ])
    if len(binding) != 1:
        raise UserError('Check the existing HR controller binding for %s.' % AHMED_LOGIN)
    binding.write({'all_companies': True})
    binding._include_companies(env['res.company'].search([('active', '=', True)]))
    audit(env, 'Controller scope updated', AHMED_LOGIN + ' - all active companies')
