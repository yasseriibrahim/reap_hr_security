"""Pure policy functions shared by Odoo and the isolated test suite."""
from argon2 import PasswordHasher, Type
from argon2.exceptions import VerificationError, InvalidHashError

HASHER = PasswordHasher(type=Type.ID)
TIMEOUT = 900
MAX_FAILURES = 5
LOCK_SECONDS = 900

FULL_SCOPE = ('Reap Solutions', 'Reap Services')
ALL_COMPANIES = '*'
AHMED_LOGIN = 'ahmedsaad@diwan.com'
CONTROLLERS = {
    'd.khalil@reapholding.com': FULL_SCOPE,
    AHMED_LOGIN: ALL_COMPANIES,
    'omar.kamally@reapholding.com': ('Reap Solutions',),
}
EDITOR = 'doha.salah@reapsolutions.com'


def encode(password, confirmation):
    if not isinstance(password, str) or not 8 <= len(password) <= 1024 or not password.strip():
        raise ValueError('Use 8 to 1024 characters.')
    if password != confirmation:
        raise ValueError('The passwords do not match.')
    return HASHER.hash(password)


def matches(encoded, password):
    if not isinstance(password, str) or len(password) > 1024:
        return False
    try:
        return HASHER.verify(encoded, password)
    except (VerificationError, InvalidHashError):
        return False


def session_valid(token, uid, companies, now):
    return bool(token and token.get('uid') == uid
                and token.get('companies') == list(companies)
                and 0 <= now - token.get('time', 0) < TIMEOUT)


def company_access(assigned, enabled):
    return sorted(set(assigned).intersection(enabled))


def expense_scope(owner, manager, reviewer, state, approver=False):
    # approver: the employee's Expense approver (expense_manager_id) reads all and edits submitted expenses.
    return {
        'read': owner or manager or reviewer or approver,
        'edit': ((owner and state == 'draft') or (manager and state in ('draft', 'submitted'))
                 or (approver and state == 'submitted')),
        'approve': manager and not owner and state == 'submitted',
        'delete': manager and state == 'draft',
    }
