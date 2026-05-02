FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MPLBACKEND=Agg \
    MPLCONFIGDIR=/tmp/matplotlib \
    XDG_CACHE_HOME=/tmp/.cache

RUN useradd --create-home --uid 1000 sandbox

RUN python -m pip install --upgrade pip setuptools wheel && \
    python -m pip install \
      numpy \
      pandas \
      matplotlib \
      seaborn \
      scipy \
      scikit-learn \
      pillow \
      requests \
      beautifulsoup4 \
      openpyxl \
      xlrd \
      reportlab \
      fpdf2 \
      sympy \
      plotly \
      nltk \
      textblob \
      cryptography \
      qrcode \
      python-docx \
      tabulate \
      rich \
      networkx \
      pdfplumber

WORKDIR /sandbox/work
USER sandbox

CMD ["python", "--version"]
