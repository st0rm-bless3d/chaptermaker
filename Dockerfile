FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS base

# FFmpeg with nothing but audio: 12 MB instead of several hundred, and far less that can go wrong.
# Branch 7.1 is the last one that reads Ogg and WAV files with an ID3 tag in front, and such audiobooks exist.
FROM base AS ffmpeg
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev make nasm xz-utils zlib1g-dev
ADD --checksum=sha256:d1406dea139dba8b99409d78222272fe25fe30cc5dad7e11c70874f45e4ed17f \
    https://ffmpeg.org/releases/ffmpeg-7.1.6.tar.xz /source.tar.xz
RUN mkdir /source && tar -xf /source.tar.xz -C /source --strip-components 1
WORKDIR /source
RUN ./configure --disable-everything --disable-autodetect --disable-doc --disable-network --disable-debug --enable-zlib \
        --disable-ffplay --enable-protocol=file,pipe \
        --enable-demuxer=aac,ac3,aiff,asf,eac3,ffmetadata,flac,image2,image2pipe,matroska,mov,mp3,ogg,pcm_s16le,w64,wav \
        --enable-muxer=flac,image2,image2pipe,ipod,md5,mp3,mp4,ogg,opus,pcm_s16le,wav \
        --enable-parser=aac,ac3,flac,mpegaudio,opus,vorbis \
        --enable-decoder=aac,aac_latm,ac3,alac,eac3,flac,mp2,mp3,mp3float,opus,pcm_f32le,pcm_s16be,pcm_s16le,pcm_s24be,pcm_s24le,pcm_s32le,pcm_u8,vorbis,wmalossless,wmapro,wmav1,wmav2 \
        --enable-encoder=aac,flac,pcm_s16le \
        --enable-bsf=aac_adtstoasc --enable-filter=aformat,anull,aresample,asetnsamples \
    && make -j"$(nproc)" && strip ffmpeg ffprobe

FROM base AS model
ADD --checksum=sha256:f628312e9fdf8686374cb01a69425c41732529d540860311f16f37cbc32cfe9b \
    https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-parakeet_tdt_transducer_110m-en-36000-int8.tar.bz2 /model.tar.bz2
RUN python -c "import tarfile; tarfile.open('/model.tar.bz2').extractall('/', filter='data')" \
    && mkdir /model && mv /sherpa-onnx-*/*.onnx /sherpa-onnx-*/tokens.txt /model/

FROM base
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends tini && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /app/
RUN pip install --no-cache-dir --no-compile --require-hashes -r /app/requirements.txt
COPY --from=ffmpeg /source/ffmpeg /source/ffprobe /usr/local/bin/
COPY --from=model /model /opt/model
COPY chaptermaker /app/chaptermaker
RUN printf '#!/bin/sh\nexec python -m chaptermaker "$@"\n' > /usr/local/bin/chaptermaker && chmod 755 /usr/local/bin/chaptermaker \
    && install -d -o 1000 -g 1000 /state
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 1000:1000
HEALTHCHECK --interval=5m --start-period=2m CMD find /state/heartbeat -mmin -5 | grep -q .
ENTRYPOINT ["tini", "--", "chaptermaker"]
CMD ["watch"]
