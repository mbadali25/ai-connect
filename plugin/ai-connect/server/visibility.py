"""How auth.allow applies to every message type of the Bridge (CLDDEV-406).

The rule is Roles.permits / Roles.can_talk (roles.py). This table is the
decision for each frame type; tests/test_server_allow_list.py fails when a
type is accepted or sent that has none here.
"""

# Types a client sends
INBOUND = {
    "register": "own names only (register_refusal); what waits is replayed through _may_read",
    "ping": "no peer data",
    "watch": "own names only (watch_refusal); live and missed messages only from who may talk",
    "list_peers": "a peer role sees who it may talk to; an observer sees everyone",
    "message": "refused unless both sides permit, before it is stored; '*' reaches only those",
    "set_state": "shown only to who may talk (peer_list, notify_when_idle)",
    "set_status": "shown only to who may talk (peer_list)",
    "notify_when_idle": "accepted for any name, so it tells nothing; fires only for who may talk",
    "history": "filtered to who may talk, and for a restricted peer to after its cut-off",
    "observe": "observer token only, unfiltered: never give it to a restricted person",
    "history_all": "observer token only, unfiltered",
    "user_send": "a restricted peer must list User:<name> to get it",
}

# Types the Bridge sends
OUTBOUND = {
    "registered": "own name",
    "standby": "own name",
    "name_free": "own name",
    "watching": "own name",
    "already_watching": "own name",
    "pong": "no peer data",
    "ping": "no peer data",
    "observing": "observer only",
    "observed": "observer only, unfiltered",
    "peers_changed": "observer only, unfiltered",
    "history_all": "observer only, unfiltered",
    "user_sent": "user only; a refused recipient is echoed back with not_allowed",
    "error": "echoes only what the client itself sent",
    "message": "only between those who may talk",
    "unread": "only what _may_read allows",
    "history": "only what _in_history allows",
    "peer_list": "only who may talk; restricted peers apart, so no short name is matched to one",
    "peer_joined": "only to who may talk",
    "peer_left": "only to who may talk",
}
