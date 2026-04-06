FROM python:3.12-slim

# System deps for asyncpg + git
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Bake FastEmbed model into the image so startup is instant
# Model: BAAI/bge-small-en-v1.5 (~90MB, 384-dim)
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5')"

# Copy bot source
COPY bot/ ./bot/
COPY guardrails/ ./guardrails/

# skills/ and guardrails/ are volume-mounted at runtime for live editing.
# We also copy guardrails/ above so the image works standalone.
COPY skills/ ./skills/

# Git config for auto-commit (AutoResearch loop)
RUN git config --global user.email "velaos@bot.local" && \
    git config --global user.name "VelaOS Bot"

# Non-root user for least privilege
RUN useradd -m -u 1000 vela && chown -R vela:vela /app
USER vela

CMD ["python", "-m", "bot.slack_bot"]
