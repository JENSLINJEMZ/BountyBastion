FROM python:3.12-slim
COPY --chmod=0555 proxy.py /opt/proxy.py
USER 10001:10001
ENTRYPOINT ["python3", "/opt/proxy.py"]
