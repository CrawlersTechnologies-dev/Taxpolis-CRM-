from accounts.roleperms import has


def can_manage(profile):
    """Issue warnings and see everyone's: the Compliance module (Compliance and the Owner)."""
    return has(profile, 'mod.compliance')
