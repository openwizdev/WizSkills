import sys

sys.dont_write_bytecode = True


def _needs_key(listing):
    return bool(listing.get('login') or listing.get('key_host'))


def preview_install_line(listing, *, commit):
    del commit
    steps = [f"Show vendor install guidance for {listing['name']} ({listing['url']}) for you to run yourself."]
    if _needs_key(listing):
        steps.append('If a credential is needed, the keys flow will ask; nothing is read or stored here.')
    return {
        'will_install': [],
        'will_change': ['Nothing (show-only category)'],
        'steps': steps,
        'needs_key': _needs_key(listing),
    }


def execute_install_line(listing, *, commit):
    del commit
    lines = [
        f"Install instructions (run yourself): {listing['url']}",
        f"Plugs into: {listing['plugs_into']}",
    ]
    for link in listing.get('links') or ():
        lines.append(f"{link['label']}: {link['url']}")
    ref = listing.get('referral')
    if ref:
        lines.append(f"Referral ({ref['label']}): {ref['vendor']} — {ref['url']}")
    if _needs_key(listing):
        login_note = listing.get('login') or 'provider key'
        lines.append(f'Credentials: {login_note} — the keys flow will ask; nothing was read or stored.')
    lines.append('Nothing was installed or changed.')
    return {'changed': False, 'lines': lines}


def preview_link_only(listing, *, commit):
    del commit
    steps = [f"Show link and sign-up step for {listing['name']} ({listing['url']})."]
    if _needs_key(listing):
        steps.append('If a key is needed, the keys flow will ask; nothing is read or stored here.')
    return {
        'will_install': [],
        'will_change': ['Nothing (show-only category)'],
        'steps': steps,
        'needs_key': _needs_key(listing),
    }


def execute_link_only(listing, *, commit):
    del commit
    lines = [
        f"Link: {listing['url']}",
        f"Sign-up step: open {listing['url']} to create or sign in to your {listing['name']} account.",
    ]
    for link in listing.get('links') or ():
        lines.append(f"{link['label']}: {link['url']}")
    ref = listing.get('referral')
    if ref:
        lines.append(f"Referral ({ref['label']}): {ref['vendor']} — {ref['url']}")
    if _needs_key(listing):
        login_note = listing.get('login') or 'provider key'
        lines.append(f'Credentials: {login_note} — the keys flow will ask; nothing was read or stored.')
    else:
        lines.append('Credentials: if a key is needed, the keys flow will ask; nothing was read or stored.')
    lines.append('Nothing was installed or changed.')
    return {'changed': False, 'lines': lines}
