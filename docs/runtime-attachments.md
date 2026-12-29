# DCC Buddy runtime attachments

The Windows Python host takes attachment limits from the current native
`getSnapshot` response. They belong to `composer` and require no new bootstrap
fields or handoff negotiation. A compatible service can lower any limit for
the current conversation.

| Composer field | What it limits | Host ceiling | When absent |
| --- | --- | ---: | --- |
| `maxAttachments` | Text files and images combined | 12 | 8 |
| `maxImages` | Images within that count | 12 | 1 |
| `totalAttachmentBytes` | Sum of UTF-8 text bytes and decoded image bytes | 12 MiB | Per-item and count limits apply within 12 MiB |
| `attachmentBytes` | UTF-8 bytes in one text file | 4,096 | Text files disabled |
| `imageBytes` | Original bytes in one image | 1 MiB | Images disabled |

The host projects the first three fields only when supplied. Each field is
independent. A positive integer is capped at the host ceiling. Zero, negative
values, booleans, strings, floats and null become zero for that field. Zero
total bytes or zero items disables all attachments. Zero images still permits
text when the other limits allow it. Ordinary prompts need no attachment quota.

For example, a three-byte UTF-8 character and two images of one and two bytes
use three slots, two image slots and six bytes of content. Names, JSON syntax
and Base64 padding count only toward the transport limit.

## Sending a turn

The bridge checks the document challenge and current DCC registration at
startup and submission. It copies the queued selection. The native session
uses limits from the latest idle snapshot for its selected conversation,
independently of the copy shown to the page. A failed read, busy conversation,
missing composer, session change or broker replacement invalidates the previous
selection. A model change requires a fresh snapshot.

The host sends one ordered `context.attachments` array in one authenticated
`send` to `/assistant/v1`. Each entry contains only `name`, `mimeType`,
`encoding` and `data`.

- Text uses `text/plain` and `text`. Empty content and NUL are invalid.
- PNG, JPEG and WebP use `base64` with standard alphabet and canonical padding.
  The host forwards the original encoded data without resizing or reordering.
- With runtime limits, repeated image content is rejected even under a new
  name. Different clipboard images may share a name. Repeating the same text
  name and content is also rejected. A legacy composer with none of the three
  new fields retains its previous handling of repeated text files.
- An outgoing handoff excludes all attachments. A received handoff and a
  `modelViews` inspection each exclude user images, including images after text.
  Session references and skills retain their separate limits.

An invalid or oversized entry rejects the whole turn before HTTP submission.
The host never sends a partial list or automatically retries a write.

## Transport and verification

Twelve 1 MiB images occupy 16,777,248 Base64 bytes before JSON metadata.
WebBridge checks the UTF-8 intent and the native client checks the complete
serialized HTTP body, including instance, operation, prompt and request ID.
Each must fit `MAX_COMPOSER_REQUEST` (18 MiB, 18,874,368 bytes). The response
limit stays at 4 MiB.

The Windows broker must enforce the same request ceiling and forward every
image in order before advertising multi-image support. The headless tests
inspect the outgoing Python request with an in-memory HTTP substitute.
They do not start a DCC, a web view, the broker or a model provider.

```powershell
vx python@3.7 -B -m unittest tests.test_runtime_attachments tests.test_handoff tests.test_web_bridge tests.test_session_contract
vx python@3.12 -B -m unittest tests.test_runtime_attachments tests.test_handoff tests.test_web_bridge tests.test_session_contract
```
