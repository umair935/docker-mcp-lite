FROM python:3.13-alpine

WORKDIR /app
COPY docker_mcp/ docker_mcp/

# The server needs the Docker socket. Mounting it gives this container the same
# power as the docker CLI, which is why every write action is opt-in.
ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "-m", "docker_mcp"]
