CC ?= gcc
PKG_CONFIG ?= pkg-config

TARGET := dist/minutes-agent-c
SRC := \
  src/main.c \
  src/minutes_logic.c \
  src/alfred_c.c \
  src/json_schema.c \
  src/logging.c \
  generated/tasks_generated.c
CFLAGS ?= -O2 -g
CFLAGS += -std=c11 -Wall -Wextra -Wno-unused-parameter
CFLAGS += -Isrc -Igenerated

PKG_CFLAGS := $(shell $(PKG_CONFIG) --cflags jansson libcurl libmicrohttpd 2>/dev/null)
PKG_LIBS := $(shell $(PKG_CONFIG) --libs jansson libcurl libmicrohttpd 2>/dev/null)
LDLIBS += $(PKG_LIBS) -lpthread -lm

ifeq ($(strip $(PKG_LIBS)),)
BREW_PREFIX ?= /opt/homebrew
CFLAGS += -I$(BREW_PREFIX)/opt/jansson/include -I$(BREW_PREFIX)/opt/curl/include -I$(BREW_PREFIX)/opt/libmicrohttpd/include
LDLIBS += -L$(BREW_PREFIX)/opt/jansson/lib -L$(BREW_PREFIX)/opt/curl/lib -L$(BREW_PREFIX)/opt/libmicrohttpd/lib
LDLIBS += -ljansson -lcurl -lmicrohttpd
endif

.PHONY: all clean run list-tasks check-deps install-layout source-tar

all: $(TARGET)

$(TARGET): $(SRC)
	mkdir -p dist
	$(CC) $(CFLAGS) $(PKG_CFLAGS) -o $@ $(SRC) $(LDLIBS)

run: $(TARGET)
	cd c >/dev/null 2>&1 || true
	./$(TARGET)

list-tasks: $(TARGET)
	./$(TARGET) --list-tasks

check-deps:
	@command -v $(CC) >/dev/null || (echo "missing compiler: $(CC)" && exit 1)
	@command -v $(PKG_CONFIG) >/dev/null || echo "pkg-config not found; falling back to -ljansson -lcurl -lmicrohttpd"

install-layout: $(TARGET)
	mkdir -p dist/resources
	cp -R resources/. dist/resources/
	cp binary-build/minutes-agent-c.env.example dist/ 2>/dev/null || true
	cp binary-build/run-minutes-agent-c.sh dist/ 2>/dev/null || true

source-tar:
	./binary-build/build-minutes-agent-c-source.sh

clean:
	rm -rf dist
