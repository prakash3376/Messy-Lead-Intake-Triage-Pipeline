# Engineering decisions

## Exact deduplication

We hash the text after trimming surrounding whitespace and converting CRLF and CR line endings to LF. PostgreSQL enforces a unique fingerprint across channels. We keep the first submitted text and metadata and write an audit event for every repeat. This handles identical copies sent by different channels. Two independent inquiries with identical text also share a lead ID. A duplicate during processing receives the existing ID and a `202`. After completion it receives the stored result and HTTP status. [PostgreSQL transaction isolation](https://www.postgresql.org/docs/17/transaction-iso.html)

## Intake validation

The form, CSV processor, and webhook can use the same validated submission and persistence service. Limiting text length bounds each record before storage. Validation errors identify the field without echoing the submitted text. The public endpoint requires no credentials, and database credentials stay on the server.

## Migration failure caught in testing

The first migration smoke test failed because Alembic could not infer the audit foreign key's column type across separate table creation calls. Declaring the column as UUID explicitly fixed the migration.
