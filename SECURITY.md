# Security

## Reporting a vulnerability

Please report vulnerabilities privately, not in a public issue, so they can be
fixed before they're known: on GitHub, the repository's Security tab, "Report a
vulnerability" ([report one](https://github.com/siftech/remmi/security/advisories/new)).
The report stays private until a fix is released.

Say what you found, how to reproduce it, and which version. We'll acknowledge
your report, keep you posted as we fix it, and credit you when the fix is
released, unless you'd rather not be named.

## Supported versions

Fixes go into the latest release. remmi is below 1.0, so upgrade to the latest
version for security fixes.

## Credentials and what remmi keeps

- **Credentials are passed in,** never read from the environment: an API key
  (`ChatClient(api_key=...)`, `McpClient(api_key=...)`) or a login
  (`SpaceTrackClient(identity=..., password=...)`) comes from your app's own
  settings. remmi never logs them, shows them in a `repr`, or makes them part
  of a cache key.
- **The response cache holds replies, unencrypted.** `ResponseCache` keeps
  replies in one SQLite file, by default in the project's
  `.cache/remmi/responses.sqlite`. Whatever a service answered (a chat
  model's completions of your prompts, say) is in that file: keep it where
  you'd keep the texts themselves, and out of version control (`.cache/` in
  `.gitignore`). `python -m remmi.cache clear` empties it.
- **Public services are asked politely** (rate limits, `Retry-After`, each
  service's usage policy), under the `user_agent` you give. Give your own,
  with a way to reach you: requests are sent under that name.
