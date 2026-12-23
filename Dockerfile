FROM rust:1.95.0-bookworm@sha256:6258907abe69656e41cd992e0b705cdcfabcbbe3db374f92ed2d47121282d4a1 AS package-verifier
RUN git clone --branch v12.6.30 --depth 1 --filter=blob:none --sparse https://github.com/phantomptr/ps5upload.git /src \
    && cd /src && test "$(git rev-parse HEAD)" = 3c06c6a944f486e0ca7c6186070f3bfe09780012 \
    && git sparse-checkout set engine third_party \
    && git submodule update --init --depth 1 -- third_party/ava1 \
    && test "$(git -C third_party/ava1 rev-parse HEAD)" = ae1d471331348e0a9d3ffbae9cddaf088b8ddbbd \
    && echo '7dd8cbad7e685a1886a8afd66de1598f66f9df66f3c6033316ae1ac862b145cb  engine/Cargo.lock' | sha256sum -c -
WORKDIR /src/engine
COPY scripts/ps5upload-fused-verify.patch /tmp/ps5upload-fused-verify.patch
RUN cd /src && git apply --check /tmp/ps5upload-fused-verify.patch \
    && git apply /tmp/ps5upload-fused-verify.patch \
    && rm /tmp/ps5upload-fused-verify.patch
COPY scripts/playshelf_verify_fih.rs crates/ps5upload-fpkg/examples/playshelf_verify_fih.rs
RUN CARGO_PROFILE_RELEASE_STRIP=symbols cargo build --locked --release -p ps5upload-fpkg --example playshelf_verify_fih \
    && install -Dm755 target/release/examples/playshelf_verify_fih /out/playshelf-verify-fih \
    && mkdir -p /out/licenses \
    && cd "$CARGO_HOME"/registry/src/index.crates.io-* \
    && find . -type f \( -iname 'license*' -o -iname 'licence*' -o -iname 'copying*' -o -iname 'copyright*' -o -iname 'notice*' -o -iname 'unlicense*' \) \
       -exec cp --parents -t /out/licenses -- {} +

FROM ubuntu:24.04@sha256:562111b88caa79c71391c0c4d3c2114a7d5c35915c20561fd893cb1e07929e6b AS runtime
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get -o Acquire::Retries=2 -o Acquire::http::Timeout=30 -o APT::Update::Error-Mode=any update \
    && apt-get -o Acquire::Retries=2 -o Acquire::https::Timeout=30 install -y --no-install-recommends python3 ca-certificates libgcc-s1 libstdc++6 \
    && sed -i 's|http://archive.ubuntu.com|https://archive.ubuntu.com|g; s|http://security.ubuntu.com|https://security.ubuntu.com|g' /etc/apt/sources.list.d/ubuntu.sources \
    && rm -rf /var/lib/apt/lists/*
COPY build/ps5upload-engine /usr/local/bin/ps5upload-engine
COPY build/bdpan-installer-linux-amd64 /tmp/bdpan-installer
COPY build/fnos-cli/fnos-cli /opt/fnos-cli/fnos-cli
RUN echo '7e12197f57f56ddeec8de8123774116a053500cd1249602ef2263a9935e77aab  /usr/local/bin/ps5upload-engine' | sha256sum -c - \
    && echo '02050e9a5ed5c5ddc314bf920c103238a669366a130e3bd43a125d83fdd00548  /tmp/bdpan-installer' | sha256sum -c - \
    && echo '08e6cd9f3017ce55b6d864ab304aba9d054b6a2af9d421a648e4d13ac62b0572  /opt/fnos-cli/fnos-cli' | sha256sum -c - \
    && chmod 755 /usr/local/bin/ps5upload-engine /tmp/bdpan-installer /opt/fnos-cli/fnos-cli \
    && /tmp/bdpan-installer --yes --keep --dir /opt/bdpan --version 3.9.0 \
    && rm /tmp/bdpan-installer \
    && rm -rf /root/.local/bdpan /tmp/bdpan-installer-*
ENV PATH="/opt/fnos-cli:/opt/bdpan:${PATH}"
RUN echo "657392621152ba79a4caf6942eaf3b26ec56b25b03d39456ae227fc680434742  $(command -v bdpan)" | sha256sum -c - \
    && bdpan version --no-check-update && ldd /usr/local/bin/ps5upload-engine

FROM runtime AS app
WORKDIR /app
# librsvg reads SVG directly. The desktop SQLite MIME description is unused.
RUN apt-get -o Acquire::Retries=2 -o Acquire::https::Timeout=30 -o APT::Update::Error-Mode=any update \
    && apt-get -o Acquire::Retries=2 -o Acquire::https::Timeout=30 install -y --no-install-recommends python3-pil librsvg2-bin \
    && rm -f /usr/share/mime/application/vnd.sqlite3.xml \
    && rm -rf /var/lib/apt/lists/*
COPY build/zxing-cpp.whl /tmp/zxing-cpp.whl
RUN echo '4e4731740113992feb35601c5c322aac7c96a7d89c5b956337c95ff53c8a3a65  /tmp/zxing-cpp.whl' | sha256sum -c - \
    && python3 -m zipfile -e /tmp/zxing-cpp.whl /opt/store-python \
    && rm /tmp/zxing-cpp.whl
ENV PYTHONPATH=/opt/store-python
COPY build/7zip-linux/7zzs /usr/local/bin/7zz
COPY build/7zip-linux/License.txt /usr/local/share/licenses/7zip/License.txt
COPY build/licenses /usr/local/share/licenses/playshelf-third-party
COPY --from=package-verifier /out/playshelf-verify-fih /usr/local/bin/playshelf-verify-fih
COPY --from=package-verifier /out/licenses/ /usr/local/share/licenses/playshelf-third-party/fih-crates/
COPY THIRD_PARTY_NOTICES.md /usr/local/share/licenses/playshelf-third-party/README.md
RUN echo '0b58a64e71ebdf53751cd954cad1cc552c6a11ef51336bee6acafbdc54c28c1f  /usr/local/bin/7zz' | sha256sum -c - \
    && chmod 755 /usr/local/bin/7zz \
    && /usr/local/bin/7zz i > /tmp/7zip-formats.txt \
    && grep -q Rar /tmp/7zip-formats.txt
COPY server.py run.py cache_manager.py resource_sources.py console_manager.py cloud_accounts.py fnos_download.py fnos_store.py site_2468c_adapter.py source_discovery.py resource_search.py archive_support.py archive_jobs.py catalog_view.py /app/
COPY cloud_control.py cloud_settings.py cloud_authorization.py cloud_library.py console_connection.py /app/
COPY package_integrity.py /app/
COPY install_plans.py component_installer.py package_bundles.py /app/
COPY qr_svg.py resource_links.py torrent_files.py /app/
COPY site_dabings_adapter.py /app/
COPY web /app/web
COPY dist/source.tar.gz /usr/local/share/playshelf/source.tar.gz
COPY dist/deploy.tar.gz dist/SHA256SUMS /opt/playshelf-deploy/
LABEL org.opencontainers.image.title="PlayShelf" \
      org.opencontainers.image.description="Self-hosted NAS game library and PS5Upload installation manager" \
      org.opencontainers.image.source="https://github.com/gengqq002/playshelf"
EXPOSE 7080 19113
CMD ["python3", "/app/run.py"]
