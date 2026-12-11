"""Hook parity (HK-2.3): one recorded payload, two implementations of a hook, one Council double —
do they DO the same?

What it does not do — read before trusting "0 different":

- it compares five things and nothing else: the exit code, stdout (as JSON when it parses as JSON,
  else as text, byte for byte), stderr when the exit code is not 0 (on exit 0 Claude
  Code hands it to no one), the requests the Council double was sent (method, path, query, headers
  that are not the transport's, body — in no particular order, because a detached request has
  none), and the files the run left under the sandbox's home, state and places. Not the hook log,
  not the time a hook took, not a write outside the sandbox;
- the payload's ``cwd``, git and every program on PATH are the machine's own and can move between
  two runs. A row whose reference answers differently on a second run is UNSTABLE and judged
  neither way; a row whose detached child outlived the wait is UNSETTLED;
- it does not decide whether a difference matters. It errs towards "different" — a Content-Type, a
  header, a file one run left — and says where;
- a sample is JUDGED only when it carries cases whose answer is known before the run and the
  reference answers every one of them right (``specs.py``): without them it cannot tell "the
  same" from "both saw nothing";
- the wait for detached children reads ``/proc``: Linux only.

Modules: ``corpus`` (payloads from the hook log), ``double`` (the Council double), ``run`` (one run
in a sandbox), ``judge`` (two implementations over a sample), ``trees`` (a commit's hooks, the
working tree's, the program placed beside them), ``specs`` (per hook: scenarios and known answers),
``coverage`` (which registrations have payloads to replay). ``python -m tests.hook_parity --help``.
"""
