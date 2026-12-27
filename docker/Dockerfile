# OpenRefine from the official release, for development and tests.
FROM eclipse-temurin:21-jre
ARG VERSION=3.10.1
ARG SHA256=806e38e415fa98c2dee400de575992514557a4e37e82c670b7cd2e34d667c4ba
RUN apt-get update && apt-get install -y --no-install-recommends curl procps \
 && rm -rf /var/lib/apt/lists/* \
 && curl -fsSL -o /tmp/or.tgz "https://github.com/OpenRefine/OpenRefine/releases/download/${VERSION}/openrefine-linux-${VERSION}.tar.gz" \
 && echo "${SHA256}  /tmp/or.tgz" | sha256sum -c - \
 && mkdir /opt/openrefine && tar -xzf /tmp/or.tgz -C /opt/openrefine --strip-components=1 && rm /tmp/or.tgz \
 && useradd -m refine && mkdir /data && chown refine /data
USER refine
WORKDIR /opt/openrefine
EXPOSE 3333
HEALTHCHECK --interval=2s --timeout=3s --retries=30 CMD curl -fsS http://localhost:3333/command/core/get-version || exit 1
# The bind address is inside the container; compose.yaml publishes it on localhost only.
CMD ["./refine", "-i", "0.0.0.0", "-H", "*", "-p", "3333", "-d", "/data", "-m", "1400M", "-x", "refine.headless=true"]
