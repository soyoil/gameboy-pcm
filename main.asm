INCLUDE "hardware.inc/hardware.inc"
INCLUDE "build/pcm.inc"

DEF PCM_ROM_START EQU $4000
DEF PCM_ROM_END EQU $8000
DEF PCM_PERIOD EQU $700
DEF PCM_TIMER_RELOAD EQU $F0

STATIC_ASSERT PCM_SAMPLE_RATE == 8192, "main.asm expects 8192 Hz PCM"
STATIC_ASSERT PCM_DATA_SIZE > 0, "PCM data must not be empty"
STATIC_ASSERT PCM_DATA_SIZE % 16 == 0, "PCM data must contain whole Wave RAM blocks"
STATIC_ASSERT PCM_BANK_COUNT >= 1, "at least one PCM bank is required"
STATIC_ASSERT PCM_BANK_COUNT <= $1FF, "PCM data exceeds the MBC5 ROM limit"
STATIC_ASSERT PCM_LAST_BANK == PCM_BANK_COUNT
STATIC_ASSERT PCM_LAST_BANK_BYTES >= 16
STATIC_ASSERT PCM_LAST_BANK_BYTES <= $4000
STATIC_ASSERT PCM_LAST_BANK_BYTES % 16 == 0
STATIC_ASSERT PCM_DATA_SIZE == \
    (PCM_BANK_COUNT - 1) * $4000 + PCM_LAST_BANK_BYTES
STATIC_ASSERT PCM_END_ADDRESS == PCM_ROM_START + PCM_LAST_BANK_BYTES


SECTION "Timer interrupt", ROM0[$50]
    jp WriteSamples


SECTION "Header", ROM0[$100]
    nop
    jp EntryPoint
    NINTENDO_LOGO
    ds $150 - @, 0


SECTION "Main", ROM0[$150]
EntryPoint:
    di
    ld sp, $DFFF

    ; LCDが動作中ならVBlankを待ってから停止する。
    ldh a, [rLCDC]
    bit 7, a
    jr z, .lcdOff
.waitVBlank
    ldh a, [rLY]
    cp 144
    jr c, .waitVBlank
    xor a
    ldh [rLCDC], a
.lcdOff

    ; MBC5のROMX窓へ最初のPCMバンクを明示的に割り当てる。
    ; DEはD=バンク番号上位、E=バンク番号下位として保持する。
    ld de, 1
    xor a
    ld [$3000], a
    inc a
    ld [$2000], a

    ; APUを初期化する。VINは接続せず、左右を最大音量にする。
    ld a, AUDENA_ON
    ldh [rAUDENA], a
    ld a, %0111_0111
    ldh [rAUDVOL], a
    xor a
    ldh [rAUDTERM], a

    ; CH3: 8192 samples/s、100%出力、長さカウンタ無効。
    ldh [rAUD3ENA], a
    ld a, AUD3LEVEL_100
    ldh [rAUD3LEVEL], a
    ld a, LOW(PCM_PERIOD)
    ldh [rAUD3LOW], a
    ld a, HIGH(PCM_PERIOD)
    ldh [rAUD3HIGH], a

    ; 最初の32サンプルを先読みしてからCH3を開始する。
    ld bc, DataStart
    call TransferSamples
    ld a, AUD3ENA_ON
    ldh [rAUD3ENA], a
    ld a, AUDHIGH_RESTART | HIGH(PCM_PERIOD)
    ldh [rAUD3HIGH], a
    ld a, AUDTERM_3_LEFT | AUDTERM_3_RIGHT
    ldh [rAUDTERM], a

    ; 4096 Hz / (256 - $F0) = 256 Hz。
    ; DIVを揃えてからタイマーを開始し、最初のブロックを約1/256秒再生する。
    xor a
    ldh [rDIV], a
    ld a, PCM_TIMER_RELOAD
    ldh [rTMA], a
    ldh [rTIMA], a
    xor a
    ldh [rIF], a
    ld a, IEF_TIMER
    ld [rIE], a
    ld a, TACF_START | TACF_4KHZ
    ldh [rTAC], a
    ei

.loop
    halt
    nop
    jr .loop


; 現在のWave RAMブロックを再生し終えたタイミングで呼ばれる。
; BC: 次に読み込むPCMデータ。DE: 現在ROMXに選択されているMBC5バンク。
WriteSamples:
    ; 最終ブロックは前回の割り込みでロード済みなので、次の割り込みで停止する。
    ld a, d
    cp HIGH(PCM_LAST_BANK)
    jr nz, .loadNextBlock
    ld a, e
    cp LOW(PCM_LAST_BANK)
    jr nz, .loadNextBlock
    ld a, b
    cp HIGH(PCM_END_ADDRESS)
    jr nz, .loadNextBlock
    ld a, c
    cp LOW(PCM_END_ADDRESS)
    jp z, FinishPlayback

.loadNextBlock
    ; 動作中のWave RAMは機種ごとにアクセス制約があるため、CH3を停止して書き換える。
    xor a
    ldh [rAUD3ENA], a
    call TransferSamples
    ld a, AUD3ENA_ON
    ldh [rAUD3ENA], a
    ld a, AUDHIGH_RESTART | HIGH(PCM_PERIOD)
    ldh [rAUD3HIGH], a

    ; ROMXの末尾まで読み終えたら、最終バンク以外では次のバンクを選択する。
    ld a, b
    cp HIGH(PCM_ROM_END)
    jr nz, .done
    ld a, d
    cp HIGH(PCM_LAST_BANK)
    jr nz, .selectNextBank
    ld a, e
    cp LOW(PCM_LAST_BANK)
    jr z, .done

.selectNextBank
    inc e
    jr nz, .writeBank
    inc d
.writeBank
    ld a, d
    ld [$3000], a
    ld a, e
    ld [$2000], a
    ld bc, PCM_ROM_START

.done
    reti


FinishPlayback:
    di
    xor a
    ldh [rTAC], a
    ld [rIE], a
    ldh [rAUDTERM], a
    ldh [rAUD3ENA], a
    ldh [rAUDENA], a
    ldh [rIF], a
.halt
    halt
    jr .halt


; BCの指す16バイトをWave RAMへ転送し、BCを16進める。
; AとHLを破壊する。呼び出し側は先にCH3を停止すること。
; call/retを含め436 T-cycle。
TransferSamples:
    ld hl, $FF30
    REPT 16
        ld a, [bc]
        ld [hli], a
        inc bc
    ENDR
    ret


FOR PCM_BANK_INDEX, 1, PCM_BANK_COUNT + 1
    SECTION "PCM bank {d:PCM_BANK_INDEX}", ROMX[PCM_ROM_START], \
        BANK[PCM_BANK_INDEX]

    IF PCM_BANK_INDEX == 1
DataStart:
    ENDC

    IF PCM_BANK_INDEX == PCM_BANK_COUNT
        INCBIN PCM_DATA_FILE, \
            (PCM_BANK_INDEX - 1) * $4000, PCM_LAST_BANK_BYTES
DataEnd:
    ELSE
        INCBIN PCM_DATA_FILE, (PCM_BANK_INDEX - 1) * $4000, $4000
    ENDC
ENDR

ASSERT DataStart == PCM_ROM_START
ASSERT BANK(DataStart) == 1
