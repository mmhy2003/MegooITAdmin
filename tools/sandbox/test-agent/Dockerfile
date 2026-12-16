# The test agent of the checks: a small ACP agent whose model is the checks' model stub, reached through the model
# relay. It is never on a real instance's agent list. The versions are the ones in backend/uv.lock.
FROM python:3.13-slim
RUN pip install --no-cache-dir agent-client-protocol==1.1.0 mcp==2.3.0 httpx2==2.18.1
COPY agent.py /agent.py
ENTRYPOINT ["python", "-u", "/agent.py"]
