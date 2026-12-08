"""remmi.parts: building message parts, describing them for provenance,
and checking them against what an endpoint accepts."""

import base64

import pytest

requests = pytest.importorskip("requests")

from remmi.parts import (
    PartError,
    check_accepted,
    digest,
    file_part,
    image_part,
    message_parts,
    text_part,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16  # enough to stand for an image


def test_parts_take_the_openai_compatible_shape():
    assert text_part("Hello") == {"type": "text", "text": "Hello"}
    image = image_part(PNG, "image/png")
    assert image["type"] == "image_url"
    url = image["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == PNG
    pdf = file_part(b"%PDF-1.7", "application/pdf", "report.pdf")
    assert pdf["type"] == "file" and pdf["file"]["filename"] == "report.pdf"
    assert pdf["file"]["file_data"].startswith("data:application/pdf;base64,")


def test_paths_give_their_type_and_name():
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as folder:
        chart = Path(folder) / "chart.png"
        chart.write_bytes(PNG)
        assert image_part(chart)["image_url"]["url"].startswith("data:image/png")
        report = Path(folder) / "report.pdf"
        report.write_bytes(b"%PDF")
        assert file_part(report)["file"]["filename"] == "report.pdf"


def test_parts_that_cant_be_sent_properly_say_why():
    with pytest.raises(PartError, match="image/png, image/jpeg"):
        image_part(b"BM...", "image/bmp")  # not a type models take
    with pytest.raises(PartError, match="needs its media_type"):
        image_part(PNG)
    with pytest.raises(PartError, match="over the limit of 10"):
        image_part(PNG, "image/png", max_bytes=10)
    with pytest.raises(PartError, match="over the limit"):
        file_part(b"x" * 11, "application/pdf", "big.pdf", max_bytes=10)


def test_parts_are_described_with_their_digests():
    expected = "ni:///sha-256;47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU"
    assert digest(b"") == expected  # the SHA-256 of nothing, in RFC 6920 form
    messages = [
        {"role": "system", "content": "Be brief."},
        {
            "role": "user",
            "content": [
                text_part("Compare these."),
                image_part(PNG, "image/png"),
                file_part(b"%PDF", "application/pdf", "a.pdf"),
                {"type": "image_url", "image_url": {"url": "https://x.org/a.png"}},
            ],
        },
    ]
    parts = message_parts(messages)
    assert [(p["message"], p["part"], p["kind"]) for p in parts] == [
        (0, 0, "text"),
        (1, 0, "text"),
        (1, 1, "image"),
        (1, 2, "file"),
        (1, 3, "image"),
    ]
    image, pdf, linked = parts[2], parts[3], parts[4]
    assert (image["media_type"], image["size"]) == ("image/png", len(PNG))
    assert image["digest"] == digest(PNG)  # the bytes the model saw
    assert pdf["name"] == "a.pdf" and pdf["digest"] == digest(b"%PDF")
    assert linked["digest"] is None and linked["url"] == "https://x.org/a.png"


def test_endpoints_refuse_what_they_dont_take_before_anything_is_sent():
    content = [text_part("Hi"), image_part(PNG, "image/png")]
    parts = message_parts([{"role": "user", "content": content}])
    check_accepted(parts, ["image/*"])  # a family
    check_accepted(parts, ["image/png", "application/pdf"])  # exact
    expected = r"message 0, part 1: .* doesn't take image/png"
    with pytest.raises(PartError, match=expected):
        check_accepted(parts, ["application/pdf"])
    link = {"type": "image_url", "image_url": {"url": "https://x.org/a.png"}}
    linked = message_parts([{"role": "user", "content": [link]}])
    check_accepted(linked, ["image/*"])  # a linked image counts as image/*


def test_chat_clients_check_parts_and_record_them():
    from remmi.chat import tool_message
    from test_chat import client_with, streamed

    content = [text_part("What's this?"), image_part(PNG, "image/png")]
    messages = [{"role": "user", "content": content}]
    client, session = client_with(streamed("A chart."), accepts=["application/pdf"])
    with pytest.raises(PartError, match="doesn't take image/png"):
        client.complete(messages)
    assert session.requests == []  # refused before sending
    client, session = client_with(streamed("A chart."), accepts=["image/*"])
    result = client.complete(messages)
    sent = session.requests[0]["json"]["messages"]
    assert sent == messages  # carried untouched
    assert [part["kind"] for part in result.parts] == ["text", "image"]
    assert result.parts[1]["digest"] == digest(PNG)
    unchecked, _ = client_with(streamed("Fine."))  # no accepts: nothing checked
    assert unchecked.complete(messages).text == "Fine."
    rendered = [text_part("Rendered:"), image_part(PNG, "image/png")]
    reply = tool_message("call_a", rendered)
    assert reply["content"] == rendered  # parts, not JSON text
    assert tool_message("call_b", {"ok": True})["content"] == '{"ok": true}'
