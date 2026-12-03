from binascii import crc_hqx
from pathlib import Path
from struct import pack
from subprocess import run
from tempfile import TemporaryDirectory


Q = 1 << 28


def encode(prefix, header, words):
    payload = header + pack(f'<{len(words)}i', *words)
    return prefix + pack('<H', len(payload) + 2) + payload + pack('<H', crc_hqx(payload, 0xffff))


def main():
    root = Path(__file__).resolve().parents[1]
    gain_header = pack('!4sIHH', b'DSP2', 41, 0, 350)
    sources = tuple((-1) ** k * (Q - k * 1337) for k in range(350))
    gain = -Q // 2
    gain_request = encode(b'\xa9\x58', gain_header, (gain, *sources))
    gain_reply = encode(b'\x58\xa9', gain_header, tuple((value * gain) >> 28 for value in sources))
    broken = gain_request[:-1] + bytes((gain_request[-1] ^ 1,))
    complex_header = pack('!4sIHH', b'DSP2', 42, 1, 88)
    vectors = ((Q // 2, -Q // 4, -Q // 2, Q), (Q, -Q, Q // 2, Q // 2)) * 44
    complex_request = encode(b'\xa9\x58', complex_header, tuple(value for row in vectors for value in row))
    products = tuple(value for a, b, c, d in vectors for value in ((a*c-b*d) >> 28, (a*d+b*c) >> 28))
    complex_reply = encode(b'\x58\xa9', complex_header, products)
    with TemporaryDirectory(prefix='dsp-serial-rtl-') as folder:
        folder = Path(folder)
        data = ''.join(''.join(f'{value:02x}\n' for value in frame) + '100\n'
                       for frame in (broken, gain_request, complex_request))
        (folder / 'uart_requests.txt').write_text(data, encoding='ascii')
        run(['iverilog', '-g2012', '-I', str(root/'src'), '-s', 'tb_audio_uart', '-o', 'audio.vvp',
             str(root/'src'/'scope_uart.v'), str(root/'src'/'audio_uart.v'),
             str(root/'sim'/'tb_audio_uart.v')], cwd=folder, check=True)
        run(['vvp', 'audio.vvp'], cwd=folder, check=True)
        assert (folder/'uart_replies.bin').read_bytes() == gain_reply + complex_reply
    print('FPGA_AUDIO_UART_PASS checksum rejection, 350 PCM samples and 88 spectral products')


if __name__ == '__main__':
    main()
