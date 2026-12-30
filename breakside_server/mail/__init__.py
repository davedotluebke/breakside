"""
Team mailing lists (Comms Phase 0).

    addresses.py  slug / alias rules and address parsing (pure)
    policy.py     who receives what, who may post, loop detection, whose
                  held mail gives way (pure)
    limits.py     how much the lists have sent, and how much they may
    rewrite.py    reading a message, and the copy of it that goes out: From
                  rewritten, list headers, the rest as it came (pure)
    transport.py  SES / file / null senders
    relay.py      the orchestrator: raw MIME in → decisions, sends, log entries
    inbound.py    SQS long-poller feeding relay.py; bounce/complaint intake
    feedback.py   the app's Give Feedback message, mailed to the help@ forward

Storage (directory, slug index, log, quarantine) is storage/mail_storage.py.
The HTTP surface is routers/mail.py. Design: TODO.Comms.md § Phase 0.
"""
