FROM docker.io/prom/alertmanager:v0.35.0@sha256:e638797febd034838eca8b98cdbd46f951e9bf7f178777aa8669167406a9946c AS alertmanager
FROM docker.io/library/node:22.23.5-alpine3.24@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a
WORKDIR /opt/mcp
# Use the published JS distribution with the dependency versions in the author's lockfile.
ADD https://raw.githubusercontent.com/kaznak/alertmanager-mcp/c31b65f3ccffb954834c282004f1d7b5cdb21b5f/package-lock.json /opt/mcp/package-lock.json
RUN npm pack alertmanager-mcp@1.0.1 --ignore-scripts --silent \
    && tar -xzf alertmanager-mcp-1.0.1.tgz --strip-components=1 \
    && rm alertmanager-mcp-1.0.1.tgz \
    && npm ci --omit=dev --ignore-scripts --no-audit --no-fund \
    && node -e "if (require('./package.json').version !== '1.0.1') process.exit(1)" \
    && node --check build/index.js
COPY --from=alertmanager /bin/alertmanager /usr/local/bin/alertmanager
RUN alertmanager --version 2>&1 | grep -F 'version 0.35.0'
COPY alertmanager.yml /etc/alertmanager/alertmanager.yml
ENV ALERTMANAGER_URL=http://127.0.0.1:9093
USER node
ENTRYPOINT ["alertmanager"]
CMD ["--config.file=/etc/alertmanager/alertmanager.yml", "--storage.path=/tmp/silences", "--cluster.listen-address=", "--web.listen-address=:9093"]
