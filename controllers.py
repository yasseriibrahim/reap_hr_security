import json
import time
from odoo import http, models
from odoo.exceptions import AccessError, UserError
from odoo.http import request, content_disposition
from odoo.addons.web.controllers.dataset import DataSet
from odoo.addons.reap_service_19.controllers.employee_contract_word import EmployeeContractWord
from .models.policy import INTERNAL, audit, controller, unlocked, department_reader, static_employee_admin
from .models.payroll import PAYROLL
from .models.policy import payroll_controller


class EmployeeContractAccess(EmployeeContractWord):
    @http.route()
    def employee_contract_word(self, ids='', **kwargs):
        if static_employee_admin(request.env) or department_reader(request.env):
            raise AccessError('Contract printing is restricted.')
        return super().employee_contract_word(ids=ids, **kwargs)


class IrHttp(models.AbstractModel):
    _inherit = 'ir.http'

    def session_info(self):
        result = super().session_info()
        if self.env.user._is_internal():
            row = controller(self.env)
            if row:
                result['reap_hr_controller'] = True
                result['reap_hr_enroll'] = not row.password_hash
        return result


def check_request(model, kwargs):
    if model.startswith(PAYROLL + ('reap.hr.',)) or model in (
            'hr.employee', 'hr.employee.public', 'hr.version', 'hr.department', 'hr.expense', 'hr.departure.wizard'):
        env = request.env(context=dict(request.env.context, **(kwargs.get('context') or {})))
        if model.startswith(PAYROLL) and controller(env) and not payroll_controller(env):
            raise AccessError('Payroll access denied.')
        if controller(env) and not unlocked(env):
            raise AccessError('REAP_HR_UNLOCK_REQUIRED')


class ProtectedDataset(DataSet):
    @http.route()
    def call_kw(self, model, method, args, kwargs, path=None):
        check_request(model, kwargs)
        return super().call_kw(model, method, args, kwargs, path)

    @http.route()
    def call_button(self, model, method, args, kwargs, path=None):
        check_request(model, kwargs)
        return super().call_button(model, method, args, kwargs, path)


class Security(http.Controller):
    @http.route('/reap/hr/verify', type='http', auth='user', methods=['POST'], csrf=True)
    def verify(self, password, operation, companies, ids='[]', confirmation='', accepted='',
               label='', rejection='', **kw):
        company_ids = json.loads(companies)
        record_ids = json.loads(ids)
        if not all(isinstance(items, list) and all(type(i) is int and i > 0 for i in items)
                   for items in (company_ids, record_ids)) or not company_ids:
            raise AccessError('Invalid selection.')
        if not set(company_ids) <= set(request.env.user.company_ids.ids):
            raise AccessError('Invalid company.')
        request.update_context(allowed_company_ids=company_ids)
        row = controller(request.env)
        if not row or request.session.uid != request.env.uid:
            raise AccessError('Controller access required.')
        if operation == 'enroll' and accepted != 'yes':
            return request.make_json_response({'error': 'Acknowledge the permanent lockout risk.'})
        error = request.env['reap.hr.security.controller']._verify(
            password, enroll=operation == 'enroll', confirmation=confirmation)
        if error:
            return request.make_json_response({'error': error})
        if operation in ('unlock', 'enroll'):
            return request.make_json_response({'ok': True})
        if operation == 'groups':
            if len(record_ids) > 1 or not label:
                return request.make_json_response({'error': 'Select a user and access change.'})
            request.session['reap_group_change'] = {
                'uid': request.env.uid, 'user_id': record_ids[0] if record_ids else False,
                'label': label, 'expires': time.time() + 60,
            }
            return request.make_json_response({'ok': True})
        # The capability is a server-only object and cannot be forged in RPC context.
        request.update_context(_reap_capability=INTERNAL)
        env = request.env
        try:
            with env.cr.savepoint():
                if operation in ('approve', 'reject'):
                    action = env['reap.hr.end.request'].browse(record_ids)._decide(operation == 'approve', rejection, label)
                elif operation in ('pdf', 'word'):
                    employees = env['hr.employee'].browse(record_ids).exists()
                    if not employees or set(employees.ids) != set(record_ids):
                        raise UserError('Select existing employees.')
                    employees.action_reap_print(operation)
                    audit(env, 'Employee contract ' + operation, str(record_ids))
                    if operation == 'word':
                        return EmployeeContractWord().employee_contract_word(ids=','.join(map(str, record_ids)))
                    content, _ = env['ir.actions.report']._render_qweb_pdf(
                        'reap_service_19.action_report_employee_contract', record_ids)
                    return request.make_response(content, headers=[
                        ('Content-Type', 'application/pdf'),
                        ('Content-Disposition', content_disposition('Employee Contract.pdf')),
                        ('Cache-Control', 'no-store'),
                    ])
                else:
                    raise UserError('Unknown protected operation.')
        except (UserError, AccessError) as exc:
            return request.make_json_response({'error': str(exc)})
        return request.make_json_response({'action': action})
