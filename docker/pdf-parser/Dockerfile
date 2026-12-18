FROM python:3.13-slim

# No network access at runtime — all deps installed at build time
RUN pip install --no-cache-dir pypdf==7.4.1 mammoth==1.12.0 python-docx==1.2.0

# Non-root user
RUN useradd -m parser
USER parser

COPY parse.py /app/parse.py
COPY sanitizer.py /app/sanitizer.py
WORKDIR /app

ENTRYPOINT ["python", "parse.py"]
