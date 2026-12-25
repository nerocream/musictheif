# MSYS2 UCRT64, build in a clean directory next to the verified FFmpeg source.
set -eu
export LC_ALL=C.UTF-8
export SOURCE_DATE_EPOCH=1789699562
export PATH="$PWD/deps/usr/bin:$PWD/deps/ucrt64/bin:/ucrt64/bin:/usr/bin"
mkdir -p src-release/pkgconfig
cd src-release
sed 's,^prefix=.*,prefix=../deps/ucrt64,' ../deps/ucrt64/lib/pkgconfig/aom.pc >pkgconfig/aom.pc
export PKG_CONFIG_LIBDIR=./pkgconfig PKG_CONFIG_PATH=./pkgconfig
# All compiler options in the public binary use stable relative paths.
../ffmpeg-9.0.2/configure \
 --prefix=/ffmpeg --target-os=mingw32 --arch=x86_64 \
 --optflags=-O2 --disable-shared --enable-static --disable-debug --disable-doc \
 --disable-autodetect --enable-pthreads --disable-w32threads \
 --disable-ffplay --disable-ffprobe --disable-devices --disable-hwaccels \
 --enable-version3 --enable-schannel --enable-zlib --enable-lzma --enable-bzlib --enable-libaom \
 --pkg-config=pkgconf --pkg-config-flags='--static --dont-define-prefix' \
 --extra-cflags='-I../deps/ucrt64/include -ffunction-sections -fdata-sections' \
 --extra-ldflags='-L../deps/ucrt64/lib -static -Wl,--gc-sections,--no-insert-timestamp' \
 --disable-encoders --enable-encoder='pcm_*,aac,png,rawvideo,wrapped_avframe,flac' \
 --disable-muxers --enable-muxer='pcm_*,hash,framehash,framemd5,md5,null,wav,rawvideo,image2,image2pipe,matroska,webm,mov,mp4,ipod,mpegts,aiff,mp3,adts,flac,ogg,opus,avi,flv,asf' \
 --disable-filters --enable-filter='aformat,format,scale,select,showinfo,trim,atrim,settb,setpts,asetpts,fps,crop,aresample,volume,transpose,hflip,vflip,rotate,pad,setsar,concat,anull,null,ashowinfo,channelsplit,channelmap,pan,amix,atempo,aresample'
# The source path defaults to an absolute path. Keep local build paths out of the binary
# and NASM dependency files even when the parent directory contains Unicode characters.
printf '%s\n' 'include ../ffmpeg-9.0.2/Makefile' > Makefile
sed -i -e 's,^SRC_PATH=.*,SRC_PATH=../ffmpeg-9.0.2,' -e 's,^SRC_LINK=.*,SRC_LINK=../ffmpeg-9.0.2,' ffbuild/config.mak
make -j8 SRC_PATH=../ffmpeg-9.0.2 SRC_LINK=../ffmpeg-9.0.2 WINDRES='windres --use-temp-file' ffmpeg.exe
./ffmpeg.exe -hide_banner -version
objdump -p ffmpeg.exe | grep 'DLL Name'
