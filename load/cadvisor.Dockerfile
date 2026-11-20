FROM python:3.14.1-slim
WORKDIR /srv
COPY requirements.lock.txt .
RUN pip install --no-cache-dir -r requirements.lock.txt py-spy==0.4.3
COPY app/ app/
COPY scripts/__init__.py scripts/init_db.py scripts/seed.py scripts/
