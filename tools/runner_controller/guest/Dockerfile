FROM docker.io/library/postgres:16-alpine@sha256:a0aa83bb6b608d6d3471e79745b6be0fd25f09d1ae6a2ad87bb4b0074816ffbf

COPY --chmod=0555 guest.sh /usr/local/bin/rehearsal-guest

USER 70:70
ENTRYPOINT ["/usr/local/bin/rehearsal-guest"]
CMD ["serve"]
