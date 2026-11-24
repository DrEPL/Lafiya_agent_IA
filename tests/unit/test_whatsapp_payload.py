"""Extraction des événements d'un payload Meta (CDC §2.2, §2.3 W3)."""

from app.services.whatsapp import parse_webhook
from tests.conftest import PHONE, TEXT, message_payload, text_message


def test_text_message() -> None:
    parsed = parse_webhook(message_payload(text_message()))
    assert len(parsed.messages) == 1
    message = parsed.messages[0]
    assert message.wamid == "wamid.TEST1"
    assert message.from_number == PHONE
    assert message.message_type == "text"
    assert message.text == TEXT
    assert message.timestamp is not None
    assert not message.wamid_generated


def test_several_messages_in_one_payload() -> None:
    parsed = parse_webhook(message_payload(text_message("wamid.A"), text_message("wamid.B")))
    assert [m.wamid for m in parsed.messages] == ["wamid.A", "wamid.B"]


def test_interactive_button_and_list_replies() -> None:
    button = {
        "from": PHONE,
        "id": "wamid.BTN",
        "type": "interactive",
        "interactive": {"type": "button_reply", "button_reply": {"id": "menu", "title": "MENU"}},
    }
    list_reply = {
        "from": PHONE,
        "id": "wamid.LIST",
        "type": "interactive",
        "interactive": {"type": "list_reply", "list_reply": {"id": "hta", "title": "Tension"}},
    }
    template_button = {
        "from": PHONE,
        "id": "wamid.TPL",
        "type": "button",
        "button": {"payload": "stop", "text": "STOP"},
    }
    parsed = parse_webhook(message_payload(button, list_reply, template_button))
    assert [(m.text, m.reply_id) for m in parsed.messages] == [
        ("MENU", "menu"),
        ("Tension", "hta"),
        ("STOP", "stop"),
    ]


def test_unsupported_type_is_kept_for_the_worker() -> None:
    image = {"from": PHONE, "id": "wamid.IMG", "type": "image", "image": {"id": "media"}}
    parsed = parse_webhook(message_payload(image))
    assert parsed.messages[0].message_type == "image"
    assert parsed.messages[0].text is None


def test_reaction_is_not_a_question() -> None:
    reaction = {
        "from": PHONE,
        "id": "wamid.REACT",
        "type": "reaction",
        "reaction": {"message_id": "wamid.ORIG", "emoji": "👍"},
    }
    parsed = parse_webhook(message_payload(reaction))
    assert parsed.messages == []
    assert parsed.reactions[0].target_wamid == "wamid.ORIG"


def test_statuses_with_errors() -> None:
    statuses = [
        {"id": "wamid.OUT1", "status": "delivered", "recipient_id": PHONE},
        {
            "id": "wamid.OUT2",
            "status": "failed",
            "recipient_id": PHONE,
            "errors": [{"code": 131047, "title": "Re-engagement message"}],
        },
    ]
    parsed = parse_webhook(message_payload(statuses=statuses))
    assert parsed.messages == []
    assert [(s.status, s.error_codes) for s in parsed.statuses] == [
        ("delivered", ()),
        ("failed", (131047,)),
    ]


def test_missing_wamid_gets_internal_id() -> None:
    message = text_message()
    del message["id"]
    parsed = parse_webhook(message_payload(message))
    assert parsed.messages[0].wamid.startswith("internal-")
    assert parsed.messages[0].wamid_generated


def test_message_without_sender_is_skipped() -> None:
    message = text_message()
    del message["from"]
    parsed = parse_webhook(message_payload(message))
    assert parsed.messages == []
    assert parsed.skipped == 1


def test_malformed_payloads_do_not_raise() -> None:
    for payload in (None, [], "texte", {"entry": "x"}, {"entry": [{"changes": [None]}]}):
        parsed = parse_webhook(payload)
        assert parsed.messages == [] and parsed.statuses == []


def test_invalid_timestamp_is_ignored() -> None:
    message = text_message()
    message["timestamp"] = "pas-une-date"
    assert parse_webhook(message_payload(message)).messages[0].timestamp is None
