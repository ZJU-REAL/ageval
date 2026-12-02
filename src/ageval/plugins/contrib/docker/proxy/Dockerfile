# Egress sidecar for environment_options.egress: llm.
# Build context is the docker plugin package directory, so egress.py is copied
# from its single source of truth rather than duplicated here.
FROM python:3.12-slim-bookworm

WORKDIR /proxy
COPY egress.py /proxy/egress.py

USER 10001:10001
ENTRYPOINT ["python3", "-u", "/proxy/egress.py"]