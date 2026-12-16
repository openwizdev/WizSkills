# Hosts

Host starts run through `scripts/host.py`, trying each configured `Host:` entry (or each Roster candidate for the role) in order when a driver returns driver v1's full refusal (`this host is full: start on the next host, or wait for a free place`). A `waits:` start (or a Roster `roster: every entry for the <role> role is full; the start waits` answer) is left for the next wake, like a ready ticket without a run, with no status note, no failure comment and nothing saved.
