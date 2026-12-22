FROM python:3.15-slim
ARG FLAG="FLAG{demo}"
ENV FLAG=$FLAG
COPY shop.py /shop.py
EXPOSE 80
CMD ["python", "-I", "/shop.py"]
