FROM python:3.14-slim-bookworm@sha256:4d84f2ac464feeb211ba2fdc3e8766446938404b01ab71b16171404119d20b85 AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt/hermes

FROM base AS build
RUN python -m pip install --no-cache-dir --disable-pip-version-check uv==0.13.5
# Hermes v1.1.1, no private fork or patches.
RUN python - <<'PY'
import hashlib, pathlib, tarfile, time, urllib.request
archive = pathlib.Path("/tmp/hermes.tar.gz")
rev = "4f19896848cf7d09d934ec99c12f1c2e6c7de6ec"
for attempt in range(3):
    try:
        with urllib.request.urlopen(f"https://codeload.github.com/NousResearch/hermes-agent/tar.gz/{rev}", timeout=90) as response, archive.open("wb") as dst:
            while chunk := response.read(1024 * 1024):
                dst.write(chunk)
        if hashlib.file_digest(archive.open("rb"), "sha256").hexdigest() != "a9048560355b4ab52b4929cda78390a6798ad1b75307d037516359d313ddd40e":
            raise ValueError("Hermes source checksum mismatch")
        break
    except Exception:
        if attempt == 2:
            raise
        time.sleep(4)
with tarfile.open(archive) as tar:
    tar.extractall("/tmp/src", filter="data")
pathlib.Path("/tmp/src/hermes-agent-" + rev).rename("/tmp/tree")
for entry in pathlib.Path("/tmp/tree").iterdir():
    entry.rename(entry.name)
archive.unlink()
PY
RUN UV_HTTP_TIMEOUT=120 UV_CONCURRENT_DOWNLOADS=5 uv sync --frozen --no-dev --extra messaging --python /usr/local/bin/python --no-cache
# Same SQLite release as the upstream Hermes v1.0.8 container (WAL support).
FROM base AS sqlite
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources && \
    apt-get -o Acquire::Retries=3 update && \
    apt-get -o Acquire::Retries=3 install -y --no-install-recommends gcc libc6-dev curl
RUN curl --retry 3 --retry-all-errors -fsSL --max-time 120 \
        https://sqlite.org/2026/sqlite-autoconf-3530400.tar.gz -o /tmp/sqlite.tgz && \
    echo "0e9483900e92cd5de8fd48d16bf9200145a61f7fd5be542a5ac81d8a9516eb9c  /tmp/sqlite.tgz" | sha256sum -c - && \
    tar -xzf /tmp/sqlite.tgz --strip-components=1 sqlite-autoconf-3530400/sqlite3.c && \
    gcc -shared -fPIC -O2 -DSQLITE_ENABLE_FTS3 -DSQLITE_ENABLE_FTS3_PARENTHESIS \
        -DSQLITE_ENABLE_FTS4 -DSQLITE_ENABLE_FTS5 -DSQLITE_THREADSAFE=1 -DSQLITE_ENABLE_RTREE \
        -DSQLITE_ENABLE_COLUMN_METADATA -DSQLITE_ENABLE_DBSTAT_VTAB -DSQLITE_SECURE_DELETE \
        -DSQLITE_ENABLE_MATH_FUNCTIONS -DSQLITE_MAX_VARIABLE_NUMBER=250000 \
        -o /tmp/libsqlite3.so.0 -Wl,-soname,libsqlite3.so.0 sqlite3.c -lm -ldl -lpthread

FROM base
COPY --from=sqlite /tmp/libsqlite3.so.0 /usr/local/lib/libsqlite3.so.0
RUN ldconfig && python -c "import sqlite3; assert sqlite3.sqlite_version == '3.53.4'"
COPY --from=build /opt/hermes /opt/hermes
# Volume initialization is independent of the runtime UID.
RUN mkdir -p /data && chmod 1777 /data
COPY --chmod=644 LICENSE /app/LICENSE
COPY --chmod=644 hermes_wechat/__init__.py hermes_wechat/adapter.py hermes_wechat/commands.py \
    hermes_wechat/config.py hermes_wechat/engine.py hermes_wechat/ledger.py \
    hermes_wechat/media.py hermes_wechat/native.py hermes_wechat/plugin.yaml /app/hermes_wechat/
COPY --chmod=644 deploy/start.py /app/start.py
RUN chmod 755 /app /app/hermes_wechat
ENV HOME=/data/user HERMES_HOME=/data/user/profile PATH="/opt/hermes/.venv/bin:${PATH}"
USER 10001:10001
ENTRYPOINT ["/opt/hermes/.venv/bin/python", "/app/start.py"]
CMD ["run"]
