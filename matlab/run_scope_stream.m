function run_scope_stream(port, readyFile)
% Serve signal generation and state-independent FIR blocks on loopback.
server = java.net.ServerSocket(port, 1, java.net.InetAddress.getByName('127.0.0.1'));
closeServer = onCleanup(@() server.close()); %#ok<NASGU>
server.setSoTimeout(30000);
marker = fopen(readyFile, 'w');
if marker < 0
    error('dsp:scope:ReadyFile', 'Could not publish scope readiness.');
end
fprintf(marker, '%d\n', server.getLocalPort());
fclose(marker);

client = server.accept();
closeClient = onCleanup(@() client.close()); %#ok<NASGU>
if port ~= 0
    client.setSoTimeout(8000);
end
client.setTcpNoDelay(true);
input = java.io.DataInputStream(java.io.BufferedInputStream(client.getInputStream()));
inputChannel = java.nio.channels.Channels.newChannel(input);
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
    if shape == 5
        channels = config(3);
        taps = config(4);
        if n < 1 || n > 16384 || n ~= fix(n) || ~ismember(channels, 1:8) || ~ismember(taps, 1:4097)
            error('dsp:scope:Config', 'Invalid FIR block request.');
        end
        batch = readSamples(inputChannel, n * channels + taps);
        samples = reshape(batch(taps+1:end), channels, []);
        result = filter(batch(1:taps), 1, samples, [], 2);
        bytes = typecast(reshape(result, 1, []), 'int8');
        output.write(bytes, int32(0), int32(numel(bytes)));
        continue;
    end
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
        raw = readSamples(inputChannel, n);
    else
        % Use the same integer phase as the Python and native generators.
        period = uint64(50000000000000);
        step = mod(uint64(floor(mod(increment, 1) * double(period) + 0.5)), period);
        phaseTicks = uint64(floor(mod(phase, 1) * double(period) + 0.5));
        ticks = mod(phaseTicks + uint64(0:n-1) .* step, period);
        cycle = double(ticks) / double(period);
        switch shape
            case 0
                wave = sin(2 * pi * cycle);
            case 1
                wave = 2 * (ticks < uint64(floor(duty * double(period) + 0.5))) - 1;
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

function samples = readSamples(channel, count)
persistent buffer
bytesNeeded = int32(count * 8);
if isempty(buffer) || buffer.capacity() ~= bytesNeeded
    buffer = java.nio.ByteBuffer.allocate(bytesNeeded);
else
    buffer.clear();
end
while buffer.hasRemaining()
    if channel.read(buffer) < 0
        error('dsp:scope:Samples', 'A sample block ended early.');
    end
end
bytes = buffer.array();
samples = reshape(typecast(bytes(1:count*8), 'double'), 1, []);
if any(~isfinite(samples))
    error('dsp:scope:Samples', 'Samples and filter coefficients must be finite.');
end
end
