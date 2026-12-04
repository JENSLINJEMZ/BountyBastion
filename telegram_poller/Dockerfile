FROM python:3.12-slim
COPY --chmod=0555 poller.py /opt/poller.py
RUN mkdir -p /data && chown 10001:10001 /data
USER 10001:10001
ENTRYPOINT ["python3", "/opt/poller.py"]
