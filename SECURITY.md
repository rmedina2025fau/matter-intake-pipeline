# Security

This is a course prototype. Use synthetic or authorized data only. It is not ready for real client records:

- Login is simulated (a user picker). No passwords, no TLS, no encryption at rest.
- One local SQLite file. Append-only tables are protected by triggers. Someone with file access can drop them and rewrite a snapshot and its hash together; detection needs a copy of the hash kept outside the file, which is not built.
- Model calls (optional Claude adapter) send document text to the Anthropic API. Send only the synthetic files in `samples/`.
- Never commit API keys. `ANTHROPIC_API_KEY` is read from the environment only.

## Reporting a problem
Open a private security advisory on this repository (Security tab, "Report a vulnerability"), or email rmedina2025@fau.edu. Please do not open a public issue for a security problem.
