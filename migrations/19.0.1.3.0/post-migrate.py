from odoo import SUPERUSER_ID, api
from odoo.addons.reap_hr_security.models.policy import audit, bind_accounts
from odoo.addons.reap_hr_security.policy import ADDITIONAL_CONTROLLERS, CONTROLLERS


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    bind_accounts(env, {login: CONTROLLERS[login] for login in ADDITIONAL_CONTROLLERS})
    for login in ADDITIONAL_CONTROLLERS:
        audit(env, 'HR controller access configured', login)
