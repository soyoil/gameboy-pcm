AUDIO ?= input.wav
DECODED_WAV ?=
BUILD_DIR := build
PCM_BIN := $(BUILD_DIR)/pcm.bin
PCM_INC := $(BUILD_DIR)/pcm.inc
PREVIEW_WAV := $(BUILD_DIR)/preview.wav
OBJECT := $(BUILD_DIR)/main.o
ROM := $(BUILD_DIR)/gameboy-pcm.gb
MAP := $(BUILD_DIR)/gameboy-pcm.map
SYM := $(BUILD_DIR)/gameboy-pcm.sym

.PHONY: all clean force setup test

all: $(ROM)

setup: uv.lock
	uv sync --locked

force:

$(PCM_BIN) $(PCM_INC) $(PREVIEW_WAV) &: force $(AUDIO) pcmgen.py pyproject.toml uv.lock
	mkdir -p $(BUILD_DIR)
	uv run --locked python pcmgen.py "$(AUDIO)" \
		--output $(PCM_BIN) \
		--metadata $(PCM_INC) \
		--preview $(PREVIEW_WAV) $(if $(DECODED_WAV),--decoded-wav "$(DECODED_WAV)")

$(OBJECT): main.asm hardware.inc/hardware.inc $(PCM_BIN) $(PCM_INC)
	rgbasm -Wall -o $@ main.asm

$(ROM): $(OBJECT)
	rgblink -p 0xFF -m $(MAP) -n $(SYM) -o $@ $<
	rgbfix -v -p 0xFF -m 0x19 -r 0 -t GAMEBOYPCM $@

test: uv.lock
	uv run --locked pytest

clean:
	rm -rf $(BUILD_DIR)
