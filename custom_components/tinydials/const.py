"""Names and limits for TinyDials."""

import re

DOMAIN = "tinydials"
DEFAULT_WORD = "tinydials"
ISSUE_TAKEN = "topic_taken"

# Stored in the config entry. Data: what the integration keeps for itself.
DATA_HOME = "home"
DATA_WORD = "word"  # the first word used last, to notice a change
DATA_STOPPED_BY = "stopped_by"
DATA_CLEAR = "clear"  # old first words whose topic still has to be cleared

# Options: what the user chose. Each entity has the CHOICE_ keys.
CONF_WORD = "word"
CONF_ENTITIES = "entities"
CHOICE_ID = "id"
CHOICE_ENTITY_ID = "entity_id"
CHOICE_NAME = "name"  # the user's short name, left out if there is none
CHOICE_CONTROL = "control"  # true if ticked, otherwise left out
CHOICE_SHOW_AS = "show_as"  # absent for automatic
CHOICE_LAST_NAME = "last_name"  # these three draw the row of a deleted entity
CHOICE_TYPE = "type"
CHOICE_UNIT = "unit"

SHUTTERS = ("shutter_up", "shutter_down")
SWITCHABLE = ("light", "switch")
DOMAINS = (*SWITCHABLE, "sensor", "binary_sensor")

MAX_ENTITIES = 64
MAX_TEXT = 64
MAX_UNIT = 16
MAX_COMMAND_BYTES = 512
MAX_HOME_BYTES = 65_536
MAX_CONFLICTS = 16
MAX_REQUESTS = 256
MAX_CALLS = 8
CALL_TIMEOUT = 10.0

REPEAT = 30.0  # seconds without a message
NUMBERS_EVERY = 5.0
BINARY_EVERY = 1.0
REFRESH_EVERY = 1.0
LOOK = 2.0  # how long an empty topic is watched
WAIT_FOR_LIVE = 90.0
TAP_AHEAD = 30.0
TAP_LATE = 35.0
REMEMBER_REQUESTS = 70.0

HOME_ID = re.compile(r"[0-9a-f]{32}")
_WORD = re.compile(r"[a-z0-9-]{1,32}")


def valid_word(word: str) -> bool:
    """Whether this can be the first word of the topics."""
    return bool(_WORD.fullmatch(word)) and not word.endswith("-command")


def home_topic(word: str) -> str:
    """The topic of the home message."""
    return f"{word}/1/home"


def command_topic(word: str) -> str:
    """The topic of taps and refresh requests."""
    return f"{word}-command/1/set"
