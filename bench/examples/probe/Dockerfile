FROM alpine:3.25.0
RUN apk add --no-cache jq netcat-openbsd && mkdir /out
COPY probe.sh /probe.sh
ENTRYPOINT ["sh", "/probe.sh"]
