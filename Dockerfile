# Runs on 64-bit ARM (for example Synology DS223j) and x86_64.
# Every dependency ships prebuilt wheels for both, so no compiler or OS packages are needed;
# time zone data comes from the tzdata Python package (selected with the TZ variable).
# The published image is built by .github/workflows/image.yml; compose.yaml chooses the
# user ID at run time, so the same image works for any owner of the data folder.
FROM python:3.12-slim
ARG PHA_UID=10001
# The home folder is writable by any user ID, since compose.yaml may run as another one.
RUN useradd --create-home --uid "$PHA_UID" pha && chmod 1777 /home/pha \
    && install -d -o pha -g pha /data /output
WORKDIR /build
COPY pyproject.toml .
COPY src/pha/ src/pha/
RUN pip install --no-cache-dir --only-binary=:all: '.[dashboard]' tzdata && rm -rf /build
ARG PHA_REVISION=""
ARG PHA_BUILT=""
ENV PHA_CONTAINER=1 PHA_DATA_DIR=/data PHA_OUTPUT_DIR=/output HOME=/home/pha \
    PYTHONUNBUFFERED=1 STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    PHA_REVISION=$PHA_REVISION PHA_BUILT=$PHA_BUILT
WORKDIR /home/pha
USER pha
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=3).close()"]
CMD ["pha", "dashboard", "--lan", "--port", "8501"]
