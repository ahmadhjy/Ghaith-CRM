# Ghaith CRM | Messaging integration

Technical handoff for Ehkina · Updated 10 December 2026

## 1. Integration overview

Ehkina connects and screens WhatsApp, Facebook and Instagram conversations. Ghaith CRM is the system of record for lead ownership and sales status. The integration uses three server-to-server flows.

- Ehkina to Ghaith: push new conversations and message events in real time.
- Ghaith to Ehkina: fetch a conversation summary on request and when a lead moves to Sold, Lost, or Unqualified.
- Ghaith to Ehkina: pull metrics for the previous Beirut calendar day and store a daily snapshot.

**What Ghaith provides** · The pilot CRM webhook URL, a dedicated inbound bearer token sent securely, CRM agent and department mappings, and a test contact. Our team configures the CRM and verifies lead creation, timestamps, summaries, and reports.

**What Ehkina provides** · Access to a test channel or WhatsApp line, webhook delivery and retry details, stable identifiers, sample event payloads, HTTPS summary/report endpoint URLs, and appropriately scoped API credentials sent securely. Please share a metric catalog with definitions, dimensions, update delays, and rate limits.

**Before connecting production** · Finish testing the summary and daily report with the pilot line. Confirm the production numbers and the CRM assignment for each before enabling the standard webhook configuration.

**Restricted pilot** · Ghaith provides a separate pilot token and enables **Ehkina pilot (Requests only)** on the CRM test user's profile. Ghaith sets `AHKINA_PILOT_WEBHOOK_TOKEN`, `AHKINA_PILOT_WHATSAPP_LINE`, and `AHKINA_PILOT_CRM_USERNAME`. The pilot receives events for that WhatsApp test line and routes them to the specified CRM account, using its CRM department. Omit `assigned_agent_id` for the pilot. The pilot login sees only its assigned pilot requests and can use inline status and summary controls. Pilot Sold transitions do not create orders. Exchange the pilot credential privately. This overrides the standard assignment rules below for pilot events.

## 2. Live events | Ehkina sends to Ghaith

**POST /api/integrations/ahkina/events/** on the Ghaith CRM host provided for the pilot. Send JSON with `Content-Type: application/json` and `Authorization: Bearer <ghaith-webhook-token>`. The token is issued by Ghaith.

```json
{
  "event_id": "evt-128",
  "event": "message.created",
  "conversation_id": "chat-796",
  "occurred_at": "2026-11-27T10:14:30+02:00",
  "channel": "whatsapp",
  "direction": "incoming",
  "whatsapp_line": "+96176123456",
  "customer_phone": "+96170123456",
  "country_code": "+961",
  "customer_name": "Example Customer",
  "destination": "Dubai"
}
```

- Required on all events: `event_id`, `event`, `conversation_id`, `occurred_at`, `channel`. Channel values are `whatsapp`, `facebook`, or `instagram`. Include `whatsapp_line` on every WhatsApp event.
- Send `conversation.started` once for a new conversation and `message.created` live for every inbound message and outbound reply, including the first message. Message events need `direction` (`incoming` or `outgoing`). Outgoing events also need `actor` (`agent` or `automation`). Automation does not count as an agent reply.
- For the first WhatsApp delivery on a conversation, include `customer_phone` alongside the receiving `whatsapp_line`. WhatsApp routing uses the receiving line, and `assigned_agent_id` can be omitted. For Facebook and Instagram, include the mapped `assigned_agent_id` on the first delivery. Use international +digits for both numbers and an ISO 8601 event timestamp with an offset. Customer name, country calling code, and travel destination are optional. All supplied values are strings.

## 3. Event handling and assignment

Keep `conversation_id` stable across deliveries and globally unique across the connected channels and lines. If your IDs are only unique per channel or line, namespace them consistently. Keep `event_id` stable when retrying. Both IDs support up to 128 characters.

Ghaith maps `whatsapp_line` to the salesperson's **Ehkina WhatsApp numbers** in Django Admin. For Facebook and Instagram it maps `assigned_agent_id` to the CRM profile. The CRM uses the matched user's active department and stores the receiving WhatsApp line with the lead. The optional destination seeds the lead on creation. Later messages update the relevant activity timestamp while assignment, destination and sales status are managed in the CRM. A first message can create a lead if it arrives ahead of the conversation-start event and includes the required creation fields.

Duplicate deliveries resolve to the same lead, and older events cannot move activity timestamps backward. A new lead returns HTTP 201 and a repeat or update returns HTTP 200.

If the customer phone is on the CRM blacklist, events for an unlinked conversation receive HTTP 200 with `{"lead_id": null, "created": false, "ignored": "blacklisted_phone"}`. Treat this as acknowledged. Existing CRM requests continue to accept activity updates.

```json
{"lead_id": 321, "created": true}
```

- **400 / 413** · Invalid JSON or body exceeds 64 KiB. Correct the request before resending. Send metadata only. Message bodies and media are unnecessary.
- **401** · Check the Ghaith-issued bearer token.
- **422** · Check field validation, the receiving-line mapping, or the agent mapping for Facebook and Instagram. Coordinate unresolved mappings with Ghaith, then replay.
- **5xx / timeout** · Retry with exponential backoff and the same identifiers. Ghaith may return 503 while the inbound credential is being configured.

For the pilot, please test one inbound message, one agent reply, an automated outbound message, a repeated delivery and an older delivery. Compare the time shown for each activity in both systems.

## 4. Summary pull | Ghaith calls Ehkina

Ghaith sends `GET https://app.ehkina.com/api/integrations/v1/conversations/{conversation_id}/summary` with the Ehkina-issued bearer token. The conversation ID comes from the webhook and is URL-encoded in the path. The CRM pulls the summary when an agent clicks Sync Summary and after a lead transitions to Sold, Lost, or Unqualified.

Ghaith also sends the request creation timestamp as a `from` query parameter in ISO 8601 UTC, with fractional seconds. Summarize only messages at or after that timestamp through the time of the call. Return `from` in the ready response with the exact timestamp used. Cache by conversation ID and start timestamp, and refresh the cached summary when newer eligible messages arrive. This lets separate CRM requests use the same WhatsApp conversation.

```json
{
  "conversation_id": "ehkina-conv-2555",
  "lead_id": "77",
  "status": "ready",
  "from": "2026-12-06T12:00:00.000000Z",
  "summary": "Customer asked about a Dubai trip in December.",
  "language": "en",
  "generated_at": "2026-12-07T09:12:04.000Z",
  "covers_through": {"message_event_id": "ehkina-msg-37045", "occurred_at": "2026-12-06T15:36:00.000Z"},
  "message_count": 6
}
```

- **200 ready** · The CRM verifies the conversation ID, applied start timestamp and generation timestamp before saving the newer summary.
- **202 pending** · The CRM waits for `Retry-After` (10 seconds in the Ehkina contract) before checking again. The CRM keeps the existing preview during generation.
- **200 empty** · There are no messages within the requested time range. The CRM leaves any saved summary intact.
- **401 / 404 / 429** · Check the configured API token for 401 and conversation or line access for 404. For 429, use `Retry-After` when provided. Ehkina documents a 120 requests per minute limit.

Summary retries run independently of lead status changes. If the summary is still preparing after the retry window, an agent can request it again from Requests.

## 5. Reports | Ghaith calls Ehkina

Ghaith sends `GET https://app.ehkina.com/api/integrations/v1/reports/daily?date=YYYY-MM-DD` with the Ehkina-issued bearer token. The report covers one Beirut calendar day and returns one row per connected WhatsApp line, including zero-activity rows. Ehkina finalizes the prior day at midnight Beirut time and recommends pulling from 00:05 onward. Only snapshots with `complete: true` are imported.

```json
{
  "date": "2026-12-06",
  "timezone": "Asia/Beirut",
  "complete": true,
  "lines": [{
    "whatsapp_line": "+96176123456",
    "new_conversations": 2,
    "active_conversations": 4,
    "customers_who_wrote": 3,
    "messages_in": 12,
    "messages_out_agent": 9,
    "messages_out_automation": 0,
    "first_agent_reply_seconds": {"median": 300, "average": 413, "replied": 2},
    "conversations_without_agent_reply": 1
  }]
}
```

First-reply times measure the interval from a customer's first message of the day to the first agent reply that same day. The CRM displays response times in seconds and keeps each line separate. A repeat import replaces the stored snapshot for that date. The CRM displays the result in the team statistics dashboard.

## 6. Ghaith deployment

Set these in the production Django settings or application environment. The outbound API token is issued by Ehkina. The pilot webhook token is the separate inbound credential configured during the webhook pilot.

```python
AHKINA_API_TOKEN = "paste_the_ehkina_api_token_here"
AHKINA_SUMMARY_URL = "https://app.ehkina.com/api/integrations/v1/conversations/{conversation_id}/summary"
AHKINA_REPORTS_URL = "https://app.ehkina.com/api/integrations/v1/reports/daily"
```

Apply migrations and reload the app. Keep the API token in the server configuration.

For the production webhook, open **Django Admin → Users → salesperson → Ehkina WhatsApp numbers** and add each of their receiving lines in international format. In **CRM profile**, select an active department and enable **Receives lead assignments**. Each number belongs to one active, non-pilot CRM user. Set a separate `AHKINA_WEBHOOK_TOKEN` in the server configuration and share it privately with Ehkina for production webhook deliveries.

- Run `python manage.py retry_ahkina_summaries --watch` in a supervised background task so pending summaries can complete after the agent leaves Requests. Run the same command without `--watch` to process currently due retries once.
- Schedule `python manage.py sync_ahkina_reports` once a day after 00:05 Beirut time. To import a particular completed day, pass `--date YYYY-MM-DD`.
