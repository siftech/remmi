# Contributing

Thank you for your interest in remmi.

**Issues are welcome; pull requests aren't accepted for now.** Please
[open an issue](https://github.com/siftech/remmi/issues) for a bug, a question,
or an idea. For a bug, say what you did, what you expected, what happened
instead, and which versions of remmi and Python you're using, and which
service it was talking to; a few lines of code reproducing it help most.
Leave out API keys, passwords, and anything a service answered that you
wouldn't publish.

Security problems go to private reporting instead: see [SECURITY.md](SECURITY.md).

## Working on remmi

To run remmi's checks on your own copy (to try a fix you then describe in an
issue, say):

```bash
poetry install --all-extras
poetry run poe check
```

The tests need no network: every service is a stand-in answering with
scripted replies. The [README](README.md#development) describes the tests and
tools.
