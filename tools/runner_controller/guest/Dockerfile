FROM docker.io/library/postgres:16-alpine3.24@sha256:ac201f17237b0d5ef84ca3c8e6a3cc4923d97d11b22a91806f202b2b567291d1

# The dedicated non-root launcher does not use the inherited root entrypoint/gosu.
RUN --mount=type=secret,id=build_ca \
    if [ -f /run/secrets/build_ca ]; then \
      export SSL_CERT_FILE=/run/secrets/build_ca; \
    fi && apk upgrade --no-cache \
    && rm -f /usr/local/bin/gosu /usr/local/bin/docker-entrypoint.sh

COPY --chmod=0555 guest.sh /usr/local/bin/rehearsal-guest

USER 70:70
ENTRYPOINT ["/usr/local/bin/rehearsal-guest"]
CMD ["serve"]
