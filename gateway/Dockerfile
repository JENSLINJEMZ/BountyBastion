FROM golang:1.27-bookworm AS recon-tools
RUN go install github.com/projectdiscovery/subfinder/v2/cmd/subfinder@latest \
 && go install github.com/projectdiscovery/httpx/cmd/httpx@latest \
 && go install github.com/owasp-amass/amass/v4/cmd/amass@latest \
 && go install github.com/sw33tLie/bbscope/v2@latest

FROM mcr.microsoft.com/playwright/python:v1.52.0-noble
ENV PYTHONUNBUFFERED=1 PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
WORKDIR /opt/gateway
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && rm -rf /root/.cache
COPY --from=recon-tools /go/bin/subfinder /go/bin/httpx /go/bin/amass /go/bin/bbscope /usr/local/bin/
COPY . .
RUN mkdir -p /evidence && chown 1000:1000 /evidence
USER 1000:1000
ENTRYPOINT ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
