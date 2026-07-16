# Contributing

Contributions are welcome! Please open an issue or pull request on GitHub.

## Development setup

```bash
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements_test.txt
```

## Running checks

```bash
ruff check custom_components tests
ruff format --check custom_components tests
pytest
```

All of these run in CI on every push and pull request, along with
[hassfest](https://developers.home-assistant.io/blog/2020/04/16/hassfest/) and
[HACS validation](https://hacs.xyz/docs/publish/action/). Please make sure they
pass before opening a pull request, and add tests for any behavior change.
