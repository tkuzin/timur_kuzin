FROM python:3.14.1-slim
WORKDIR /srv
COPY requirements.lock.txt .
RUN pip install --no-cache-dir -r requirements.lock.txt pika==1.3.2
COPY app/ app/
COPY scripts/__init__.py scripts/init_db.py scripts/seed.py scripts/
COPY tests/ tests/
