FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && mkdir /dados && chown 10001:10001 /dados
COPY pagamentos.py .
USER 10001:10001
ENV PYTHONUNBUFFERED=1
CMD ["python", "pagamentos.py"]
