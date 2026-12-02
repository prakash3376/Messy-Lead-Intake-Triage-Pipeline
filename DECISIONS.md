# Engineering decisions

## Exact deduplication

We hash the text after trimming surrounding whitespace and converting CRLF and CR line endings to LF. PostgreSQL enforces a unique fingerprint across channels. We keep the first submitted text and metadata and write an audit event for every repeat. This handles identical copies sent by different channels. Two independent inquiries with identical text also share a lead ID. A duplicate during processing receives the existing ID and a `202`. After completion it receives the stored result and HTTP status. [PostgreSQL transaction isolation](https://www.postgresql.org/docs/17/transaction-iso.html)

## Intake validation

The form, CSV processor, and webhook can use the same validated submission and persistence service. Limiting text length bounds each record before storage. Validation errors identify the field without echoing the submitted text. The public endpoint requires no credentials, and database credentials stay on the server.

## CSV processing and rate limits

Uploads save independently validated rows and return before processing. Three workers per API process claim rows in PostgreSQL and recover expired claims after a restart. CSV and direct intake share the same rate limit, so a large batch takes several minutes at five Gemini requests per minute. This preserves provider capacity and exposes partial failures while clients poll. [PostgreSQL row locking](https://www.postgresql.org/docs/17/sql-select.html) · [Gemini rate limits](https://aistudio.google.com/docs/rate-limits)

## Extraction, enrichment, and routing

Gemini proposes structured fields and intent. Pydantic validates its response, and the backend clears optional values it cannot find in the message. A bounded retry handles transient failure. When both attempts fail, the saved lead goes to review. Website checks disable automatic redirects and connect to validated public IPs while retaining the original hostname for TLS. An MX record verifies that a domain accepts mail, but cannot tell us whether an individual mailbox exists. A live website can qualify a lead who uses a free email as their contact address, but it cannot prove that the sender represents that company.

## Migration failure caught in testing

The first migration smoke test failed because Alembic could not infer the audit foreign key's column type across separate table creation calls. Declaring the column as UUID explicitly fixed the migration.
