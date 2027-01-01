# Contributing

Open an issue describing the scenario and expected behavior. Do not include real booking confirmations, credentials, user identifiers, or private links. New tests should use invented booking data or mocked responses.

For code changes, run `python -m unittest discover -s tests` before opening a pull request. Use the `PriceConnector` interface for new price sources; prefer documented APIs and respect provider access restrictions. Report security issues privately to the maintainer through GitHub if private vulnerability reporting is available, rather than posting exploit details or user data.
