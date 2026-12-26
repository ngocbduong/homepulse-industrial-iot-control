# Two images from one build: the hub (runs at home) and cloud-history (runs wherever Kafka runs).
FROM rust:1-bookworm AS build
WORKDIR /build
COPY . .
# The tests run here on purpose: an image with a broken rule or a broken privacy filter cannot be built.
RUN cargo test --locked --quiet
# Built without the "testkit" feature, which would open a door past the login.
RUN cargo build --locked --release

FROM debian:bookworm-slim AS runtime
RUN useradd --create-home --uid 10001 homepulse && mkdir -p /app/data && chown homepulse /app/data
WORKDIR /app
USER homepulse

FROM runtime AS cloud-history
COPY --from=build /build/target/release/homepulse-cloud-history /usr/local/bin/
CMD ["homepulse-cloud-history"]

FROM runtime AS hub
COPY --from=build /build/target/release/homepulse-hub /usr/local/bin/
EXPOSE 8000
# Each password check borrows 16 MB. Blocks above 1 MB go straight back to the system instead of staying with the process.
ENV MALLOC_MMAP_THRESHOLD_=1048576
CMD ["homepulse-hub"]
