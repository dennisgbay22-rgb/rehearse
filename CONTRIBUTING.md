# Contributing

Thanks for wanting to help. Rehearse is small on purpose: pure Python, no dependencies, and a test for every
behaviour that matters.

## Getting started

```
git clone https://github.com/dennisgbay22-rgb/rehearse
cd rehearse
python -m pip install -e .
cd tests && python -m unittest -v
```

The tests start real Rehearse servers over MCP and talk to a local web API, a local mail server, a stand-in GitHub
and a stand-in second MCP server, so they need no network and no accounts.

## What makes a good change

- **One behaviour, one test.** A fix comes with a test that fails without it.
- **Honest limits.** If something can't be guaranteed, the code says "may or may not have happened" rather than
  guessing, and the README says so too.
- **No new dependencies** in the core. Rehearse has to install anywhere Python runs.
- **Plain words** in messages people and agents read: say what happened and what to do next.

## Licence of contributions

Rehearse is licensed under the PolyForm Noncommercial License 1.0.0. By contributing, you agree that your
contribution is licensed under the same terms, and that the maintainer may also offer it under commercial licences.

## Questions

Open a discussion or an issue, or write to [dennisgbay22@gmail.com](mailto:dennisgbay22@gmail.com).
