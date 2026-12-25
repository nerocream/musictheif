"""A short original piano study. CC64 sustains well past the bass key releases."""
from pathlib import Path
import random
import subprocess
import mido

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "tests"
STEM = HERE / "春日小练习"
FF = ROOT / "tools/ffmpeg.exe"
SF = ROOT / "tools/mscore-dist/MuseScore 4/sound/MS Basic.sf3"
SYNTH = next((ROOT / "tools/fluidsynth").glob("*/bin/fluidsynth.exe"))

# Four beats per bar. Eighth-note broken chords against a cantabile right hand.
PHRASE = [
    ((48,55,60,64), [(72,1),(76,1),(79,1),(76,1)]),
    ((45,52,57,60), [(81,1.5),(79,.5),(76,1),(72,1)]),
    ((41,48,53,57), [(77,1),(77,.5),(76,.5),(74,1),(72,1)]),
    ((43,50,55,59), [(71,1),(74,1),(79,2)]),
    ((48,55,60,64), [(76,1),(79,1),(84,1.5),(83,.5)]),
    ((45,52,57,60), [(81,2),(76,1),(72,1)]),
    ((38,45,50,53), [(74,.5),(76,.5),(77,1),(81,1),(77,1)]),
    ((43,50,55,59), [(79,1.5),(77,.5),(74,1),(71,1)]),
    ((40,47,52,55), [(71,1),(76,1),(79,1),(83,1)]),
    ((45,52,57,60), [(84,2),(83,1),(81,1)]),
    ((41,48,53,57), [(81,1),(77,1),(76,1),(72,1)]),
    ((43,50,55,59), [(74,1),(71,1),(67,2)]),
    ((48,55,60,64), [(72,1),(76,1),(79,1),(76,1)]),
    ((41,48,53,57), [(81,1.5),(79,.5),(77,1),(76,1)]),
    ((43,50,55,59), [(74,1),(79,1),(71,2)]),
    ((48,55,60,64), [(72,4)]),
]

def write_reference():
    rng = random.Random(131)
    mid = mido.MidiFile(type=0, ticks_per_beat=960)
    track = mid.add_track()
    events = []
    def emit(beat, msg):
        events.append((round(beat*960), msg))
    def note(beat, pitch, duration, velocity):
        t = beat + rng.uniform(.002,.012)
        emit(t, mido.Message("note_on", note=pitch, velocity=velocity+rng.randint(-3,3)))
        emit(t+duration, mido.Message("note_off", note=pitch, velocity=0))
    emit(0, mido.MetaMessage("set_tempo",tempo=mido.bpm2tempo(96)))
    for i, (chord, melody) in enumerate(PHRASE):
        base = i*4
        for start, amount in [(.045, 116), (3.90,0)]:
            emit(base+start, mido.Message("control_change",control=64,value=amount))
        if i == 15:
            for p in chord[:-1]:
                note(base, p, 3.72, 60)
        else:
            for j, ix in enumerate((0,1,2,3,2,1,2,1)):
                note(base+j*.5, chord[ix], .37 if j else .31, 62 if ix==0 else 54)
        pos = base
        for p, d in melody:
            note(pos, p, d*.9, 80)
            pos += d
    last = 0
    for t, msg in sorted(events, key=lambda x:x[0]):
        track.append(msg.copy(time=t-last))
        last = t
    mid.save(STEM.with_suffix(".mid"))
    print("reference notes", sum(msg.type=="note_on" for msg in track))

def run(*args):
    subprocess.run(list(map(str, args)), check=True, cwd=ROOT)
if __name__ == "__main__":
    write_reference()
    wav = STEM.with_suffix(".wav")
    run(SYNTH, "-ni", "-F", wav, "-T", "wav", "-r", "44100", "-g", "1.0", "-R", "0",
        "-C", "0", SF, STEM.with_suffix(".mid"))
    run(FF, "-y", "-nostdin", "-v", "error", "-i", wav,
        "-filter_complex","[0:a]showwaves=s=640x240:mode=cline:rate=12:colors=seaGreen|teal,format=yuv420p[v]",
        "-map","[v]", "-map","0:a:0", "-c:v","libx264","-preset","ultrafast", "-crf","25",
        "-c:a","aac","-b:a","192k", STEM.with_suffix(".mp4"))
