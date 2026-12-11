"""The review load run: a real review on the stand at ten times big-crm's largest (ADR-169).

    uv run python -m tests.load.review --help

Four steps, each a subcommand, because each has its own owner and its own wait:

    make-repo        the project's git repository, built from `tests.scale_profile` x HEADROOM
    rules            its rulebook, written through the product's own API
    serve-reviewer   a stand-in for the Messages API the host worker's `claude -p` is pointed at
    follow           the review run, polled to its end, with its phases timed

What the run establishes, and what it does not, is written in `world` and `reviewer`.
"""
