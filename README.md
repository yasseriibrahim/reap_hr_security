# REAP HR Security · Odoo 19

This addon depends on reap_service_19, hr_expense and hr_payroll_account.
The Odoo Python environment needs argon2-cffi 23.1 or newer.

## Installation assumptions

The post-install hook resolves active internal logins and companies by exact,
case-insensitive name. It stops on a missing or ambiguous match. Controllers
with a fixed scope must already have the named companies in Allowed Companies.

| Account | Employee role | Payroll scope |
| --- | --- | --- |
| d.khalil@reapholding.com | Controller | Reap Solutions and Reap Services |
| Aelokr@reapholding.com | Controller | Allowed Companies |
| mnaggar@reapholding.com | Controller | Allowed Companies |
| Haitham.Fouad@reapsolutions.com | Controller | Allowed Companies |
| m.alamir@reapsolutions.com | Controller | Allowed Companies |
| ahmed.abdelsalam@reapsolutions.com | Controller | Allowed Companies |
| Mohamed.Karam@reapservices.com | Controller | Allowed Companies |
| ahmedsaad@diwan.com | Controller | All active companies |
| Omar.kamally@reapholding.com | Controller (Reap Solutions) | None |
| Doha.salah@reapsolutions.com | Editor | None |

Review these mappings in policy.py before installation. Subsequent checks use
the stored user and company IDs. Payroll also requires a login listed in
PAYROLL_CONTROLLERS. The module leaves existing Odoo login
passwords unchanged.

Version 19.0.1.3.0 enrolls the first four controllers listed under Allowed
Companies. Version 19.0.1.4.0 adds Ahmed Abdelsalam and Mohamed Karam.
For these six users, controller scope follows the companies selected in Odoo
that are also in the user's Allowed Companies. Changes to res.users.company_ids
take effect without another upgrade.

Upgrading to 19.0.1.2.0 adds all active companies to Ahmed's allowed companies
and HR controller scope. Newly created and reactivated companies are added
automatically. His default company and security password stay unchanged.

## Verification

Each controller enrolls a separate password of at least eight characters.
Only an Argon2id hash is persisted. There is no reset or recovery operation.
Forgetting the password permanently loses protected access in the application.
The fifth consecutive failed check locks verification for 15 minutes.
Session authorization expires after 15 minutes of inactivity or a company
selection change. Use HTTPS for the web client.

## Workflows

- HR Security → Employee Deletion History lists approved permanent deletions.
  HR Security → Security Audit lists enrollment, verification, employee,
  role, payroll report and payslip export events.
- In Settings > Users > Access Rights, the six protected groups are HR Manager,
  Employees > Administrator, Static Employee Data Admin, Department Admin,
  Payroll Accountant and Petty Cash Accountant. A controller verifies grants
  and revocations with their HR Security password. Changes are audited.
  Company assignments can be saved at the same time. The controller's payroll
  scope does not limit group assignment. Accounting access remains limited
  to delegated companies and standard accounting permissions.
- Department Admin and Static Employee Data Admin can edit existing employees'
  nonfinancial details in their allowed companies. Department Admin also
  includes the Departments menu. Neither group permits employee creation,
  deletion, termination or salary changes.
- Employees can create and edit their own draft expenses. The employee's direct
  manager receives the review activity and can approve or refuse the submission.
  This requires an active internal user with company access and Expenses Team
  Approver or higher. Employees who manage their own department or are listed as
  their own direct manager review their own submissions without needing team
  access. They receive an activity and an in-app notification and must approve
  manually. Department managers retain their editing and draft deletion permissions.
- Payroll accounting entries and linked reversals and payments are classified
  separately. The installation hook classifies existing payslip and batch
  moves, their reversals and directly reconciled payments.

## Verification boundary

The sources have not been installed or exercised against a live Odoo registry.
Review existing customizations and privileges in a test database before use.
Check company switching, employee creation, both print formats, expense
submission, accounting reconciliation, scheduled jobs, exports, attachments,
and other modules using sudo or raw SQL. ORM restrictions cannot secure direct
database/server access or privileged code. Audit records are application logs,
not tamper-proof records against database owners.

Reapply this addon after upgrading modules that redefine the HR Manager
implied groups, employee print actions or Payroll menu. Uninstalling removes
its private records, including the enrollment hashes and audit trail.
