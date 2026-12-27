{
    'name': 'REAP HR Security',
    'version': '19.0.1.2.0',
    'license': 'LGPL-3',
    'depends': ['reap_service_19', 'hr_expense', 'hr_payroll_account'],
    'external_dependencies': {'python': ['argon2-cffi>=23.1.0']},
    'data': [
        'security/security.xml',
        'security/ir.model.access.csv',
        'views/security.xml',
        'views/hr.xml',
    ],
    'assets': {'web.assets_backend': [
        'reap_hr_security/static/src/security.xml',
        'reap_hr_security/static/src/security.js',
        'reap_hr_security/static/src/expense_list.js',
        'reap_hr_security/static/src/gm_company.js',
        'reap_hr_security/static/src/gm_company.xml',
    ]},
    'post_init_hook': 'setup_security',
    'installable': True,
}
