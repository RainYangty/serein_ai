# Bot core only.  llama.cpp runs on the host or another machine.
# Set LLAMA_AUTOSTART=false and point LLM_BASE_URL at the server.
FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY src ./src
COPY config ./config
RUN pip install --no-cache-dir -e '.[server]'
COPY .env.example ./
ENV LLAMA_AUTOSTART=false
RUN mkdir -p /app/data
EXPOSE 8787 8790
CMD ["python", "-m", "serein_ai", "run"]
