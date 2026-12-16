# The probe agent of the sandbox checks: it runs no model and answers, one JSON line a question, what a sandbox can
# reach, what is mounted and which variables it holds. It is never on a real instance's agent list.
FROM python:3.13-slim
COPY probe.py /probe.py
ENTRYPOINT ["python", "-u", "/probe.py"]
