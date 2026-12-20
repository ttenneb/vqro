"""A single foreground process holds each OSC 7501 status until its private FIFO controller advances it."""
import sys


def run(control, output):
    def emit(state):
        output.write(f'\x1b]7501;state={state}:app=e2e\x07')
        output.flush()

    emit('working')
    for line in control:
        state = line.strip()
        if state == 'exit':
            return
        if state not in ('blocked', 'done'):
            raise ValueError('unknown fixture phase')
        emit(state)


if __name__ == '__main__':
    with open(sys.argv[1], encoding='utf-8') as control:
        run(control, sys.stdout)
