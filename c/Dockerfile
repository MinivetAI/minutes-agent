FROM debian:12-slim

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       build-essential \
       ca-certificates \
       libcurl4-openssl-dev \
       libjansson-dev \
       libmicrohttpd-dev \
       pkg-config \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src
COPY . /src

RUN make clean \
    && make \
    && make install-layout
