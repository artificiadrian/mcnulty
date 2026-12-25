FROM python:3.15-slim
RUN mkdir /out && chown 65534:65534 /out
COPY solve.py /solve.py
USER 65534:65534
CMD ["python", "/solve.py", "/task/instructions.md", "/out"]
