FROM debian:bookworm AS build

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    cmake \
    pkg-config \
    libmosquitto-dev \
    libgtest-dev \
    nlohmann-json3-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src
COPY CMakeLists.txt CMakePresets.json ./
COPY include ./include
COPY src ./src
COPY tests ./tests
# The image is only produced if the unit tests of the shared core pass.
RUN cmake -S . -B build/release -DCMAKE_BUILD_TYPE=Release \
    && cmake --build build/release -j"$(nproc)" \
    && ctest --test-dir build/release --output-on-failure

FROM debian:bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends libmosquitto1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --no-create-home homepulse \
    && mkdir -p /var/lib/homepulse && chown homepulse /var/lib/homepulse

COPY --from=build /src/build/release/homepulse_mqtt_device /usr/local/bin/homepulse_mqtt_device
USER homepulse
# Boot history lives here; mount a volume so it survives the container being recreated.
VOLUME /var/lib/homepulse
ENTRYPOINT ["/usr/local/bin/homepulse_mqtt_device"]
