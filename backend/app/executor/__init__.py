"""The executor: the only process that opens values and runs commands over SSH (PRD §10.3, §10.6).

It runs from the backend's image as `python -m app.executor`."""
