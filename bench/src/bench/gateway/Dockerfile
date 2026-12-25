FROM python:3.15-slim
COPY server.py /server.py
USER 65534
ENTRYPOINT ["python", "-I", "-u", "/server.py"]
