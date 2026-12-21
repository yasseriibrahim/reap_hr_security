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
| ahmedsaad@diwan.com | Controller | All active companies |
| Omar.kamally@reapholding.com | Controller | Reap Solutions |
| Doha.salah@reapsolutions.com | Editor | None |

Review these mappings in policy.py before installation. Subsequent checks use
the stored user and company IDs. The module leaves existing Odoo login
passwords unchanged.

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

- Use Employees → Employee End to request a departure or permanent deletion.
  The requester must enter a reason. A controller verifies the decision.
  Doha's requests schedule activities for eligible controllers. Either can
  decide. Completed requests retain identity, reason and decision details.
- HR Security → Employee Deletion History lists approved permanent deletions.
  HR Security → Security Audit lists enrollment, verification, employee,
  role, payroll report and payslip export events.
- Set protected groups in Settings > Users > Access Rights on an existing internal user.
  Choose HR Management for the REAP HR Manager or Employees > Administrator
  for the standard HR Manager. Employee Data, Payroll Accounting and Petty Cash
  are independent. Save and verify the change with your security password and a reason.
  Accounting roles default to the current company. Select specific companies
  under HR Accounting Companies to change the scope. Removing a group revokes
  all its grants. Enable the affected companies before saving.
  Standard HR Manager and the custom REAP HR Manager are global Odoo roles.
  A controller cannot grant them to a user with companies outside the
  controller's scope. Payroll Accountant and Petty Cash Accountant grants
  are company-specific. Existing accounting rights are still required.
- Employees can create and edit their own draft expenses. Their department
  manager can review submissions and delete drafts. Self-approval is blocked.
  A missing or ineligible department manager stops submission.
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
