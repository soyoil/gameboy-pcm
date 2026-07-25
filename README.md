# gameboy-pcm

Game Boyの波形メモリ音源（CH3）を256 Hzで書き換え、8192 samples/sの
4-bit PCMを再生する実験です。音源データはMBC5のROMバンク1以降へ配置します。

## 必要なもの

- Python 3.11以降
- [uv](https://docs.astral.sh/uv/)
- RGBDS 1.0.1以降

`hardware.inc` はGitサブモジュールです。未取得の場合は先に初期化してください。

```sh
git submodule update --init
uv sync --locked
```

## ROMを作る

WAVに加え、MP3、FLAC、AAC/M4A、Ogg Vorbis/Opusなど、PyAV内蔵のFFmpegが
デコードできる音源を指定できます。MP4などの動画コンテナでは先頭の音声
ストリームを使用します。

```sh
make AUDIO=/path/to/input.mp3
```

次のファイルが `build/` に生成されます。

- `gameboy-pcm.gb`: MBC5ヘッダーとチェックサムを設定したROM
- `pcm.bin`: 8192 Hz、4-bit、高ニブル先行のPCMデータ
- `pcm.inc`: PCMサイズ、バンク数、最終アドレスなどのRGBDS定数
- `preview.wav`: リサンプリング・量子化後の確認用音声
- `gameboy-pcm.map` / `gameboy-pcm.sym`: RGBDSのマップとシンボル

各ROMXバンクは16 KiB固定です。変換器は入力の長さから必要バンク数を計算し、
最後の32サンプルに満たない部分を無音値8で埋めます。MBC5の上限からPCMは
最大511バンク（約34分）です。

## 変換器だけを使う

```sh
uv run --locked python pcmgen.py input.mp3 \
  --output build/pcm.bin \
  --metadata build/pcm.inc \
  --preview build/preview.wav \
  --decoded-wav build/decoded.wav \
  --channel mix \
  --gain 1.0
```

WAV以外はPyAVを通してPythonプロセス内でPCMへデコードされるため、外部の
`ffmpeg` コマンドは必要ありません。`--decoded-wav` を指定すると、ゲーム
ボーイ向けのリサンプリングと量子化を行う前の音声をPCM16 WAVとして保存します。
Makefileから保存する場合は次のように指定できます。

```sh
make AUDIO=input.mp3 DECODED_WAV=build/decoded.wav
```

ステレオ入力は既定で左右を平均します。`--channel left` または
`--channel right` で片側だけを使用できます。従来の変換器に近い強い増幅が
必要な場合は `--gain 4` を指定してください。

## テスト

```sh
make test
```

`main2.asm` はCH1を利用する別方式の初期実験で、現在のMakefileからは
ビルドされません。
