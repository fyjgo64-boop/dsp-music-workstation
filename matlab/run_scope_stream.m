function run_scope_stream(port, readyFile)
% Serve DDS or supplied samples over SSH-forwarded loopback.
server = java.net.ServerSocket(port, 1, java.net.InetAddress.getByName('127.0.0.1'));
closeServer = onCleanup(@() server.close()); %#ok<NASGU>
server.setSoTimeout(30000);
marker = fopen(readyFile, 'w');
if marker < 0
    error('dsp:scope:ReadyFile', 'Could not publish scope readiness.');
end
fclose(marker);

client = server.accept();
closeClient = onCleanup(@() client.close()); %#ok<NASGU>
client.setSoTimeout(8000);
client.setTcpNoDelay(true);
input = java.io.DataInputStream(java.io.BufferedInputStream(client.getInputStream()));
inputChannel = java.nio.channels.Channels.newChannel(input);
sampleBuffer = java.nio.ByteBuffer.allocate(4096 * 8);
output = client.getOutputStream();
while true
    try
        n = input.readDouble();
    catch problem
        if isa(problem, 'matlab.exception.JavaException') && ...
                isa(problem.ExceptionObject, 'java.io.EOFException')
            return;
        end
        rethrow(problem);
    end
    config = [n, zeros(1, 8)];
    for index = 2:9
        config(index) = input.readDouble();
    end
    shape = config(2);
    if any(~isfinite(config)) || n < 1 || n > 4096 || n ~= fix(n) || ~ismember(shape, 0:4)
        error('dsp:scope:Config', 'Invalid scope request.');
    end
    increment = config(3);
    amplitude = config(4);
    offset = config(5);
    duty = config(6);
    alpha = config(7);
    phase = config(8);
    history = config(9);
    if shape == 4
        sampleBuffer.clear();
        sampleBuffer.limit(int32(n * 8));
        while sampleBuffer.hasRemaining()
            if inputChannel.read(sampleBuffer) < 0
                error('dsp:scope:Samples', 'The formula sample block ended early.');
            end
        end
        bytes = sampleBuffer.array();
        raw = reshape(typecast(bytes(1:n*8), 'double'), 1, []);
        if any(~isfinite(raw))
            error('dsp:scope:Samples', 'Formula samples must be finite.');
        end
    else
        cycle = mod(phase + (0:n-1) * increment, 1);
        switch shape
            case 0
                wave = sin(2 * pi * cycle);
            case 1
                wave = 2 * (cycle < duty) - 1;
            case 2
                wave = 1 - 4 * abs(cycle - 0.5);
            otherwise
                wave = 2 * cycle - 1;
        end
        raw = min(1, max(-1, amplitude * wave + offset));
    end
    processed = filter(alpha, [1, alpha - 1], raw, (1 - alpha) * history);
    bytes = typecast(reshape([raw; processed], 1, []), 'int8');
    output.write(bytes, int32(0), int32(numel(bytes)));
end
end
