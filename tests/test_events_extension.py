import pytest
from pydantic import ValidationError

from evolution_api_mcp.directory import Directory
from evolution_api_mcp.events import EVENT_TYPE, MessageFilter, _matches

ME = "393935873723@s.whatsapp.net"
LID_CHAT = "97160951509218@lid"
LID_PHONE = "420608102220@s.whatsapp.net"
GROUP = "120363000000000000@g.us"


def _row(remote, *, alt=None, participant=None, participant_alt=None, message_type="conversation", message=None):
    return {
        "key": {
            "id": "ABC",
            "fromMe": False,
            "remoteJid": remote,
            "remoteJidAlt": alt,
            "participant": participant,
            "participantAlt": participant_alt,
        },
        "messageType": message_type,
        "message": message if message is not None else {"conversation": "hi"},
    }


def _mention(*jids):
    return {"extendedTextMessage": {"text": "@you", "contextInfo": {"mentionedJid": list(jids)}}}


def test_empty_arguments_are_no_filter_and_the_schema_lists_the_six_arguments():
    flt = MessageFilter.model_validate({})
    assert flt.chats == [] and flt.kind == "all" and flt.mentions_me is False
    assert set(EVENT_TYPE["inputSchema"]["properties"]) == {
        "chats",
        "kind",
        "mentions_me",
        "senders_allow",
        "senders_deny",
        "types_ignore",
    }
    assert EVENT_TYPE["inputSchema"]["additionalProperties"] is False


def test_phone_numbers_become_chat_ids_and_chat_ids_are_kept():
    flt = MessageFilter.model_validate({"chats": ["+393331234567", LID_CHAT], "senders_deny": [" 393331234567 "]})
    assert flt.chats == ["393331234567@s.whatsapp.net", LID_CHAT]
    assert flt.senders_deny == ["393331234567@s.whatsapp.net"]


@pytest.mark.parametrize("arguments", [{"foo": 1}, {"kind": "bogus"}, {"chats": ["abc"]}])
def test_invalid_arguments_are_refused(arguments):
    with pytest.raises(ValidationError):
        MessageFilter.model_validate(arguments)


def test_chat_filter_matches_the_alternate_id_of_a_lid_chat():
    row = _row(LID_CHAT, alt=LID_PHONE)
    assert _matches(row, MessageFilter(chats=["420608102220"]), None)
    assert not _matches(row, MessageFilter(chats=["393331234567"]), None)


def test_kind_groups_drops_a_direct_message_and_direct_drops_a_group_message():
    direct = _row(LID_CHAT, alt=LID_PHONE)
    group = _row(GROUP, participant=LID_CHAT, participant_alt=LID_PHONE)
    assert not _matches(direct, MessageFilter(kind="groups"), None)
    assert not _matches(group, MessageFilter(kind="direct"), None)
    assert _matches(group, MessageFilter(kind="groups"), None)


def test_sender_lists_use_the_group_participant_and_its_alternate():
    group = _row(GROUP, participant=LID_CHAT, participant_alt=LID_PHONE)
    assert not _matches(group, MessageFilter(senders_deny=["420608102220"]), None)
    assert _matches(group, MessageFilter(senders_allow=["420608102220"]), None)
    assert not _matches(group, MessageFilter(senders_allow=["393331234567"]), None)


def test_ignored_types_drop_a_sticker():
    sticker = _row(LID_CHAT, message_type="stickerMessage", message={"stickerMessage": {}})
    assert not _matches(sticker, MessageFilter(types_ignore=["sticker"]), None)
    assert _matches(_row(LID_CHAT), MessageFilter(types_ignore=["sticker"]), None)


def test_mentions_me_keeps_group_messages_that_mention_this_number_and_every_direct_message():
    names = Directory(me=frozenset({ME}))
    flt = MessageFilter(mentions_me=True)
    mentioned = _row(GROUP, participant=LID_CHAT, message_type="extendedTextMessage", message=_mention(ME))
    other = _row(
        GROUP, participant=LID_CHAT, message_type="extendedTextMessage", message=_mention("393331234567@s.whatsapp.net")
    )
    assert _matches(mentioned, flt, names)
    assert not _matches(other, flt, names)
    assert not _matches(_row(GROUP, participant=LID_CHAT), flt, names)
    assert _matches(_row(LID_CHAT), flt, names)
