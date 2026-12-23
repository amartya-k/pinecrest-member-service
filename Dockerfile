FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py index.html ./
USER 10001
CMD ["sh","-c","exec uvicorn main:app --no-access-log --host 0.0.0.0 --port ${PORT:-8000}"]
