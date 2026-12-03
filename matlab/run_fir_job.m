function run_fir_job(inputPath, outputPath)
%RUN_FIR_JOB Offline FIR filtering with an optional protocol-v1 benchmark.
%   run_fir_job(INPUTPATH, OUTPUTPATH) loads x and h from a MAT v5 or v7
%   file, filters x along dimension 1 with zero initial state, and saves
%   y, status, and compute_seconds to OUTPUTPATH as MAT v7.
%
%   A protocol-v1 request also contains protocol_version=1, case_id, and
%   repeats. In that mode the response also contains the echoed
%   protocol_version and case_id, one compute_ms value per filter
%   repetition, and device. An uncaught error gives matlab -batch a
%   nonzero exit status.

    narginchk(2, 2);

    inputPath = local_path(inputPath, 'inputPath');
    outputPath = local_path(outputPath, 'outputPath');

    if ~isfile(inputPath)
        error('run_fir_job:InputNotFound', ...
            'Input MAT file does not exist or is not a file: %s', inputPath);
    end

    outputFolder = fileparts(outputPath);
    if isempty(outputFolder)
        outputFolder = pwd;
    end
    if ~isfolder(outputFolder)
        error('run_fir_job:OutputFolderNotFound', ...
            'Output folder does not exist: %s', outputFolder);
    end

    try
        request = load(inputPath);
    catch cause
        error('run_fir_job:LoadFailed', ...
            'Unable to load input MAT file "%s": %s', inputPath, cause.message);
    end

    if ~isfield(request, 'x')
        error('run_fir_job:MissingVariable', ...
            'Input MAT file "%s" must contain variable x.', inputPath);
    end
    if ~isfield(request, 'h')
        error('run_fir_job:MissingVariable', ...
            'Input MAT file "%s" must contain variable h.', inputPath);
    end

    x = request.x;
    h = request.h;
    local_validate_samples(x);
    local_validate_coefficients(h);
    h = h(:);

    protocolMode = isfield(request, 'protocol_version');
    if protocolMode
        protocol_version = request.protocol_version;
        if ~(isnumeric(protocol_version) && isreal(protocol_version) ...
                && isscalar(protocol_version) ...
                && isfinite(double(protocol_version)) ...
                && double(protocol_version) == 1)
            error('run_fir_job:UnsupportedProtocol', ...
                'protocol_version must be the scalar value 1.');
        end
        if ~isfield(request, 'case_id')
            error('run_fir_job:MissingProtocolField', ...
                'Protocol-v1 input must contain variable case_id.');
        end
        case_id = local_case_id(request.case_id);
        if ~isfield(request, 'repeats')
            error('run_fir_job:MissingProtocolField', ...
                'Protocol-v1 input must contain variable repeats.');
        end
        repeats = local_repeats(request.repeats);
    else
        repeats = 1;
    end

    if protocolMode
        compute_ms = zeros(1, repeats);
        for k = 1:repeats
            started = tic;
            y = filter(h, 1, x, [], 1);
            compute_ms(k) = toc(started) * 1000;
        end
        compute_seconds = compute_ms(end) / 1000;
    else
        started = tic;
        y = filter(h, 1, x, [], 1);
        compute_seconds = toc(started);
    end

    if ~isequal(size(y), size(x))
        error('run_fir_job:UnexpectedOutputShape', ...
            'Filtered output shape %s does not match input shape %s.', ...
            mat2str(size(y)), mat2str(size(x)));
    end

    status = 'ok';

    try
        if protocolMode
            device = ['MATLAB ' version('-release')];
            save(outputPath, 'y', 'status', 'compute_seconds', ...
                'protocol_version', 'case_id', 'compute_ms', 'device', '-v7');
        else
            save(outputPath, 'y', 'status', 'compute_seconds', '-v7');
        end
    catch cause
        error('run_fir_job:SaveFailed', ...
            'Unable to save output MAT file "%s": %s', outputPath, cause.message);
    end
end

function p = local_path(value, name)
    if isstring(value)
        if ~isscalar(value)
            error('run_fir_job:InvalidPath', ...
                '%s must be a character row vector or string scalar.', name);
        end
        p = char(value);
    elseif ischar(value)
        if size(value, 1) ~= 1
            error('run_fir_job:InvalidPath', ...
                '%s must be a character row vector or string scalar.', name);
        end
        p = value;
    else
        error('run_fir_job:InvalidPath', ...
            '%s must be a character row vector or string scalar.', name);
    end
    if isempty(strtrim(p))
        error('run_fir_job:InvalidPath', '%s must not be empty.', name);
    end
end

function local_validate_samples(x)
    if ~isa(x, 'double')
        error('run_fir_job:InvalidX', ...
            'x must be a double matrix; received class %s.', class(x));
    end
    if ~isreal(x)
        error('run_fir_job:InvalidX', 'x must be real.');
    end
    if isempty(x)
        error('run_fir_job:InvalidX', 'x must be nonempty.');
    end
    if ~ismatrix(x)
        error('run_fir_job:InvalidX', ...
            'x must be a two-dimensional samples-by-channels matrix.');
    end
    if ~all(isfinite(x(:)))
        error('run_fir_job:InvalidX', 'x must contain only finite values.');
    end
end

function local_validate_coefficients(h)
    if ~isa(h, 'double')
        error('run_fir_job:InvalidH', ...
            'h must be a double vector; received class %s.', class(h));
    end
    if ~isreal(h)
        error('run_fir_job:InvalidH', 'h must be real.');
    end
    if isempty(h)
        error('run_fir_job:InvalidH', 'h must be nonempty.');
    end
    if ~isvector(h)
        error('run_fir_job:InvalidH', 'h must be a row or column vector.');
    end
    if ~all(isfinite(h(:)))
        error('run_fir_job:InvalidH', 'h must contain only finite values.');
    end
end

function caseId = local_case_id(value)
    if ischar(value)
        if size(value, 1) ~= 1
            error('run_fir_job:InvalidCaseId', ...
                'case_id must be a nonempty character row vector or string scalar.');
        end
        caseId = value;
    elseif isstring(value)
        if ~isscalar(value) || strlength(value) == 0
            error('run_fir_job:InvalidCaseId', ...
                'case_id must be a nonempty character row vector or string scalar.');
        end
        caseId = char(value);
    else
        error('run_fir_job:InvalidCaseId', ...
            'case_id must be a nonempty character row vector or string scalar.');
    end
    if isempty(caseId)
        error('run_fir_job:InvalidCaseId', 'case_id must be nonempty.');
    end
end

function repeats = local_repeats(value)
    if ~(isnumeric(value) && isreal(value) && isscalar(value) ...
            && isfinite(double(value)))
        error('run_fir_job:InvalidRepeats', ...
            'repeats must be a positive integer scalar.');
    end
    valueAsDouble = double(value);
    if valueAsDouble < 1 || valueAsDouble ~= floor(valueAsDouble)
        error('run_fir_job:InvalidRepeats', ...
            'repeats must be a positive integer scalar.');
    end
    repeats = valueAsDouble;
end
