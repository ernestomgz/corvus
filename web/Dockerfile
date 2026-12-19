# Python 3.11+, pip, node for Tailwind build
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE 1
ENV PYTHONUNBUFFERED 1

WORKDIR /app

# System deps
RUN apt-get update && apt-get install -y \
    postgresql-client \
    build-essential \
    libpq-dev \
    curl \
    nodejs \
    npm \
    unzip \
    && rm -rf /var/lib/apt/lists/*

# Install pip deps
COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

# Keep frontend dependencies outside /app so the Compose bind mount can use them.
ENV CORVUS_NODE_MODULES=/opt/corvus-frontend/node_modules
COPY package.json package-lock.json /opt/corvus-frontend/
RUN npm --prefix /opt/corvus-frontend ci --no-fund --no-audit

# Copy app
COPY . .

# Entrypoint
COPY start.sh /start.sh
RUN chmod +x /start.sh

EXPOSE 8000
CMD ["/start.sh"]
