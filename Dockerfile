FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN --mount=type=secret,id=ca,target=/tmp/ca.crt if [ -f /tmp/ca.crt ]; then export PIP_CERT=/tmp/ca.crt; fi; pip install --no-cache-dir -r requirements.txt && useradd -m tomato && mkdir /data && chown tomato /data
COPY --chown=tomato:tomato *.py run.sh ./
USER tomato
ENV DB=/data/tomato.db
VOLUME ["/data"]
EXPOSE 8000
CMD ["sh", "run.sh"]
