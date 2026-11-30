# Ghaith CRM | Messaging integration

Technical handoff for Ehkina · Proposed contract · 27 November 2026

## 1. Integration overview

Ehkina connects and screens WhatsApp, Facebook and Instagram conversations. Ghaith CRM is the system of record for lead ownership and sales status. The integration uses three server-to-server flows.

- Ehkina to Ghaith: push new conversations and message events in real time.
- Ghaith to Ehkina: fetch a conversation summary on request and when a lead moves to Sold, Lost, or Unqualified.
- Ghaith to Ehkina: pull metrics for the previous Beirut calendar day and store a daily snapshot.

**What Ghaith provides** · The pilot CRM webhook URL, a dedicated inbound bearer token sent securely, CRM agent and department mappings, and a test contact. Our team configures the CRM and verifies lead creation, timestamps, summaries, and reports.

**What Ehkina provides** · Access to a test channel or WhatsApp line, webhook delivery and retry details, stable identifiers, sample event payloads, HTTPS summary/report endpoint URLs, and appropriately scoped API credentials sent securely. Please share a metric catalog with definitions, dimensions, update delays, and rate limits.

**Before connecting production** · Confirm payload shapes and authentication in both directions, share pilot agent IDs, and agree on the report pull time after data for the day is complete. This document specifies Ghaith’s supported interface and proposed response shapes for Ehkina to confirm or implement.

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
  "assigned_agent_id": "agent-42",
  "destination": "Dubai"
}
```

- Required on all events: `event_id`, `event`, `conversation_id`, `occurred_at`, `channel`. Channel values are `whatsapp`, `facebook`, or `instagram`. Include `whatsapp_line` on every WhatsApp event.
- Send `conversation.started` once for a new conversation and `message.created` live for every inbound message and outbound reply, including the first message. Message events need `direction` (`incoming` or `outgoing`). Outgoing events also need `actor` (`agent` or `automation`). Automation does not count as an agent reply.
- For the first delivery on a conversation, include the mapped `assigned_agent_id` and, for WhatsApp, `customer_phone`. Use international +digits for both numbers and an ISO 8601 event timestamp with an offset. Customer name, country calling code, and travel destination are optional. All supplied values are strings.

## 3. Event handling and assignment

Keep `conversation_id` stable across deliveries and globally unique across the connected channels and lines. If your IDs are only unique per channel or line, namespace them consistently. Keep `event_id` stable when retrying. Both IDs support up to 128 characters.

Ghaith maps `assigned_agent_id` to a CRM user whose active department is used on lead creation. The receiving WhatsApp line is stored with the lead. The optional destination seeds the lead on creation. Later messages update the relevant activity timestamp while assignment, destination and sales status are managed in the CRM. A first message can create a lead if it arrives ahead of the conversation-start event and includes the required creation fields.

Duplicate deliveries resolve to the same lead, and older events cannot move activity timestamps backward. A new lead returns HTTP 201 and a repeat or update returns HTTP 200.

```json
{"lead_id": 321, "created": true}
```

- **400 / 413** · Invalid JSON or body exceeds 64 KiB. Correct the request before resending. Send metadata only. Message bodies and media are unnecessary.
- **401** · Check the Ghaith-issued bearer token.
- **422** · Check field validation or the agent mapping. Coordinate unresolved mappings with Ghaith, then replay.
- **5xx / timeout** · Retry with exponential backoff and the same identifiers. Ghaith may return 503 while the inbound credential is being configured.

For the pilot, please test one inbound message, one agent reply, an automated outbound message, a repeated delivery and an older delivery. Compare the time shown for each activity in both systems.

## 4. Summary pull | Ghaith calls Ehkina

Provide an HTTPS GET endpoint that accepts `conversation_id` as a query parameter and an Ehkina-issued bearer token. Ghaith will call this endpoint when an agent asks to sync a summary and after a CRM lead transitions to Sold, Lost, or Unqualified. Please confirm whether it generates a fresh summary or gives the most recent completed summary.

```json
{
  "conversation_id": "chat-796",
  "summary": "Customer asked about a Dubai trip in December.",
  "generated_at": "2026-11-27T10:20:00+02:00"
}
```

Return HTTP 200 with the matching conversation ID, the completed summary as non-empty text (up to 50,000 characters), and its original generation timestamp with a timezone offset. Ghaith retains the newer copy if an older summary is returned. Summary failures leave the CRM lead status and saved summary intact. Please document how your API responds when a summary is pending or missing so we can agree on the recovery flow.

## 5. Reports | Ghaith calls Ehkina

Provide an HTTPS GET endpoint that accepts `date=YYYY-MM-DD` and `timezone=Asia/Beirut`, using the Ehkina-issued bearer token. Start with a daily snapshot after the previous day is complete. Please confirm finalization time, supported report metrics, available channel and line breakdowns, and whether the response is paginated. The example shows the normalized format currently accepted by Ghaith.

```json
{
  "date": "2026-11-26",
  "metrics": [{
    "report": "Reply performance",
    "label": "Median first response",
    "value": "8.4",
    "unit": "minutes",
    "channel": "whatsapp",
    "line": "+96176123456"
  }]
}
```

Return one object per metric and breakdown (up to 5,000 per day). `report`, `label` and `value` are required strings. `unit`, `channel`, and `line` are optional strings. Individual fields support up to 250 characters. Return an empty metrics list when a completed day has no data. A repeat pull replaces the stored snapshot for that date.

**Ghaith deployment configuration** · Set `AHKINA_WEBHOOK_TOKEN`, `AHKINA_API_TOKEN`, `AHKINA_SUMMARY_URL`, and `AHKINA_REPORTS_URL` in the application environment or Django settings. Schedule `python manage.py sync_ahkina_reports` daily after Ehkina confirms its reporting data is ready. To reimport a completed day, pass `--date YYYY-MM-DD`. Keep tokens in the server configuration and exchange them out of band.
