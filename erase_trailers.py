from collections import defaultdict, Counter
from datetime import timedelta, datetime
from difflib import SequenceMatcher
from hashlib import sha1
from pathlib import Path
from random import sample
from shutil import copy2

from phrydy.mediafile import MediaFile
from progress.bar import IncrementalBar
from send2trash import send2trash

from folders import radio_folder
from tools import check_previous

ChecklistType = dict[str, bool | str]
frame_start = b'\xff\xfe'
test_mode = False
compare_length = 1153  # first ~30s
max_cut = int(0.9 * compare_length)  # anything more than this is probably an error
hash_size = 1  # just use the first N characters of a hash
list_filename = radio_folder / 'trailers_erased.md'


def erase_trailers(only_known: bool = False, limit: int | timedelta | list[str] = timedelta(seconds=60),**kwargs) -> str:
    """Search for repeated segments in MP3 files in the radio folder, and erase those segments from the files.
    Set only_known=True to only search for known repeats (stored in repeats.txt) , otherwise it will compare every file
    to all the previous ones.
    Uses a time limit of 60 seconds by default; set the limit to -1 to search all files, set a number of files,
    or pass a list of files to examine."""
    # Limitation: it doesn't tend to find repeats from the end of the file. Probably because those bits don't sync
    # neatly to frame boundaries. Potentially could use acoustID to compare the raw audio - but then we have to either
    # figure out how many frames to chop, or re-encode to MP3.
    # https://pypi.org/project/pyacoustid/
    # and use audioread to get the PCM data

    toast = []
    if not radio_folder.exists():
        return ''  # doesn't exist on every computer
    # os.chdir(radio_folder)
    repeat_file = radio_folder / 'repeats.txt'
    digest = {}  # store each file's digest in a dict
    repeats = repeat_file.read_text().splitlines()
    print(f'{len(repeats)} known repeats')
    checklist = read_checklist()
    start_time = datetime.now()
    if isinstance(limit, list):
        file_list = [radio_folder / file for file in limit]
    else:
        file_list = list(radio_folder.glob('*.mp3', case_sensitive=False))
        # remove any deleted files from checklist
        checklist = {unbump(filename.stem): checklist.get(unbump(filename.stem), False) for filename in file_list}
        last_index = limit if isinstance(limit, int) else len(file_list)
        file_list = sample(file_list, last_index)
    for file in file_list:
        if isinstance(limit, timedelta) and datetime.now() - start_time >= limit:
            print('Time limit reached')
            break
        cut_length = 0
        frames = file.read_bytes().split(frame_start)
        this_digest = ''.join(sha1(frame).hexdigest()[:hash_size] for frame in frames[:compare_length])
        try:
            other_file = next(f for f, d in digest.items() if d == this_digest)
            if other_file.stat().st_size == file.stat().st_size:
                # digest and file length are identical to a previous file, almost certainly a duplicate
                print(f'{file.name} is duplicate of {other_file.name} - deleting')
                send2trash(file)
                checklist.pop(unbump(file.stem))
                continue
        except StopIteration:
            pass

        # compare with known repeats
        for repeat in repeats:
            if repeat in this_digest:
                index = this_digest.index(repeat)
                length = len(repeat)
                print(f'{file.name}: found {repeat[:10]} at {index}, {length=}')
                if length > max_cut:
                    print('= too long, ignoring')
                    continue
                this_digest = this_digest.replace(repeat, '', 1)
                del frames[index:index + length]
                cut_length += write_mp3_file(file, frames) or length * 0.13
        if not only_known:
            # compare with previous files
            matcher = SequenceMatcher(autojunk=False)
            matcher.set_seq2(this_digest)  # SequenceMatcher computes and caches detailed info about the second sequence
            bar = IncrementalBar(file.name, max=len(digest))
            all_matches = [get_matches(prev_digest, matcher, bar) for prev_digest in digest.values()]
            for prev_file, matches in zip(digest.keys(), all_matches):
                if matches:
                    print(f'- {prev_file} {matches}')
                    repeated_length = 0
                    for match in matches[::-1]:  # reverse order so we don't mess up the indices
                        repeat = this_digest[match.b:match.b + match.size]
                        repeated_length += len(repeat)
                        if repeat not in repeats:
                            repeats.append(repeat)
                            open(repeat_file, 'a').write(repeat + '\n')
                        this_digest = this_digest.replace(repeat, '', 1)
                        matcher.set_seq2(this_digest)  # reset the matcher since we've changed the digest
                        del frames[match.b:match.b + match.size]
                    cut_length += write_mp3_file(file, frames) or repeated_length * 0.13
            print('')  # new line after progress bar
        digest[file] = this_digest
        if cut_length:
            toast.append(f'{file.stem}, {cut_length:.0f}s')
            checklist[unbump(file.stem)] = f'{cut_length:.0f}s'
            write_checklist(checklist)
    if toast:
        return '\n'.join(sorted(toast)) + '\n' + cut_bars(checklist)
    return ''


def get_matches(prev_digest, matcher, bar):
    bar.next()
    matcher.set_seq1(prev_digest)
    # MP3 frame size is 26ms, so 38 frames is about a second
    return [match for match in matcher.get_matching_blocks()
            if max_cut > match.size > 38 * hash_size and match.size % hash_size == 0]


def write_mp3_file(file: Path, frames: list[bytes]) -> float:
    """Rewrite an MP3 file."""
    if not test_mode:
        original_length = MediaFile(file).length
        send2trash(file)  # don't just overwrite it in case something goes wrong!
        # copy2(file, file + '.orig.mp3')
        file.write_bytes(frame_start.join(frames))
        return original_length - MediaFile(file).length
    else:
        return 0  # don't guess length in test mode


def unbump(name: str) -> str:
    """Return an unbumped version of the file name
    i.e. 2026-02-01 (bumped from 2026-10-05) xxx -> 2026-02-21 xxx."""
    return (name[:10] + name[35:]) if '(bumped from ' in name else name


def read_checklist() -> ChecklistType:
    """Read in checklist from file: Markdown format with checkboxes, and cut length listed after each checked entry."""
    checklist: ChecklistType = {}
    for line in list_filename.read_text().splitlines():
        stem = line[6:]
        cut_length = line.startswith('- [x] ')
        if cut_length:
            stem, cut_length = stem.rsplit(', ', maxsplit=1)
        checklist[stem] = cut_length
    return checklist


def produce_list():
    """Check previous alerts and tick off on a list which trailers have been erased."""
    checklist: ChecklistType = read_checklist()
    for line in check_previous('✂  erase_trailers', days_before=740):
        stem, cut_length = line.rsplit(', ', maxsplit=1)
        if stem in checklist:
            checklist[stem] = cut_length
            write_checklist(checklist)


def cut_bars(checklist: ChecklistType) -> str:
    """Count cut length for each month of audio files."""
    bars = "▁▂▃▄▅▆▇█"
    total_cuts = Counter()
    for stem, cut_length in checklist.items():
        total_cuts[stem[:7]] += int(checklist[stem].rstrip('s'))  # e.g. 2026-11
    biggest_cut = max(total_cuts.values())
    return ''.join([bars[round((len(bars) - 1) * cut_length / 4)] for _, cut_length in sorted(total_cuts.items())])


def write_checklist(checklist: ChecklistType):
    list_filename.open('w').write('\n'.join([
        (f'- [x] {filename}, {cut_length}' if cut_length else f'- [ ] {filename}')
        for filename, cut_length in sorted(checklist.items())
    ]))


if __name__ == '__main__':
    # test_mode = True
    # print(erase_trailers(limit=5))
    produce_list()