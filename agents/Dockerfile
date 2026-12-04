FROM nousresearch/hermes-agent:latest
COPY --chmod=0555 adapter.py /opt/adapter.py
# Keep the official root entrypoint; Hermes' s6 wrapper drops to its runtime user.
CMD ["python3", "/opt/adapter.py"]
