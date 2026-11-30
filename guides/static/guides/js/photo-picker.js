/**
 * Selector progresivo de fotografías.
 * Mantiene una FileList acumulada en el input con nombre para que FormData y
 * las validaciones Django existentes sigan funcionando sin cambios.
 */
(function () {
    'use strict';

    var MAX_FILE_SIZE = 25 * 1024 * 1024;
    var ALLOWED_MIME_TYPES = {
        'image/jpeg': true,
        'image/jpg': true,
        'image/png': true,
        'image/webp': true,
        'image/heic': true,
        'image/heif': true,
        'image/heic-sequence': true,
        'image/heif-sequence': true,
        'image/x-heic': true,
        'image/x-heif': true
    };
    var ALLOWED_NAME_PATTERN = /\.(jpe?g|png|webp|heic|heif)$/i;

    function fileKey(file) {
        return [file.name, file.size, file.lastModified].join(':');
    }

    function formatSize(bytes) {
        if (bytes < 1024 * 1024) {
            return Math.max(1, Math.round(bytes / 1024)) + ' KB';
        }
        return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
    }

    function isAllowedFile(file) {
        var type = (file.type || '').toLowerCase();
        if (ALLOWED_MIME_TYPES[type]) return true;
        if (!type || type === 'application/octet-stream') {
            return ALLOWED_NAME_PATTERN.test(file.name || '');
        }
        return false;
    }

    function setOutputFiles(input, files) {
        var transfer = new DataTransfer();
        files.forEach(function (file) { transfer.items.add(file); });
        input.files = transfer.files;
    }

    function buildHeicPlaceholder() {
        var placeholder = document.createElement('div');
        placeholder.className = 'photo-preview-placeholder';
        placeholder.setAttribute('role', 'img');
        placeholder.setAttribute('aria-label', 'Foto HEIC');
        placeholder.innerHTML =
            '<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" ' +
            'stroke="currentColor" stroke-width="2">' +
            '<rect x="3" y="3" width="18" height="18" rx="2"/>' +
            '<circle cx="8.5" cy="8.5" r="1.5"/>' +
            '<path d="m21 15-5-5L5 21"/></svg>' +
            '<span>HEIC</span>';
        return placeholder;
    }

    function initPicker(root) {
        var output = root.querySelector('[data-photo-output]');
        var previewList = root.querySelector('[data-photo-previews]');
        var selection = root.querySelector('[data-photo-selection]');
        var count = root.querySelector('[data-photo-count]');
        var maxFiles = Math.max(1, Number(root.dataset.maxFiles || 1));
        var files = Array.prototype.slice.call(output.files || []);
        var objectUrls = [];
        var cameraFallback = false;

        function setStatus(text, kind) {
            var status = root.querySelector('[data-photo-status]');
            if (!status) return;
            status.textContent = text || '';
            status.classList.toggle('is-error', kind === 'error');
            status.setAttribute(
                'aria-live',
                kind === 'error' ? 'assertive' : 'polite'
            );
        }

        function updateActionState() {
            var limitReached = files.length >= maxFiles;
            root.querySelectorAll('[data-photo-open]').forEach(function (button) {
                button.disabled = limitReached;
                button.setAttribute(
                    'aria-disabled',
                    limitReached ? 'true' : 'false'
                );
            });
        }

        function render() {
            objectUrls.forEach(URL.revokeObjectURL);
            objectUrls = [];
            previewList.innerHTML = '';

            files.forEach(function (file, index) {
                var url = URL.createObjectURL(file);
                objectUrls.push(url);

                var item = document.createElement('div');
                item.className = 'photo-preview';

                var image = document.createElement('img');
                image.src = url;
                image.alt = 'Vista previa de ' + file.name;
                image.addEventListener('error', function () {
                    if (!image.parentNode) return;
                    image.parentNode.replaceChild(buildHeicPlaceholder(), image);
                });

                var info = document.createElement('div');
                info.className = 'photo-preview-info';

                var name = document.createElement('div');
                name.className = 'photo-preview-name';
                name.textContent = file.name;

                var size = document.createElement('div');
                size.className = 'photo-preview-size';
                size.textContent = formatSize(file.size);

                info.appendChild(name);
                info.appendChild(size);

                var remove = document.createElement('button');
                remove.type = 'button';
                remove.className = 'photo-remove';
                remove.textContent = 'Quitar';
                remove.setAttribute('aria-label', 'Quitar ' + file.name);
                remove.addEventListener('click', function () {
                    files.splice(index, 1);
                    setOutputFiles(output, files);
                    render();
                    setStatus('', '');
                    var nextFocus =
                        root.querySelector('[data-photo-open]:not(:disabled)') ||
                        output;
                    if (nextFocus) nextFocus.focus();
                });

                item.appendChild(image);
                item.appendChild(info);
                item.appendChild(remove);
                previewList.appendChild(item);
            });

            selection.hidden = files.length === 0;
            count.textContent = files.length > 0
                ? files.length + ' de ' + maxFiles +
                    (maxFiles === 1 ? ' foto' : ' fotos')
                : '';

            updateActionState();
        }

        function addFiles(incoming) {
            var incomingFiles = Array.prototype.slice.call(incoming || []);
            if (!incomingFiles.length) return;

            var known = {};
            files.forEach(function (file) { known[fileKey(file)] = true; });

            var messages = [];
            var added = 0;

            for (var i = 0; i < incomingFiles.length; i += 1) {
                var file = incomingFiles[i];

                if (files.length >= maxFiles) {
                    messages.push(
                        'Límite alcanzado: máximo ' + maxFiles +
                        (maxFiles === 1 ? ' foto.' : ' fotos.')
                    );
                    break;
                }

                if (!isAllowedFile(file)) {
                    messages.push(
                        '"' + file.name + '" no es JPG, PNG, WEBP ni HEIC.'
                    );
                    continue;
                }

                if (file.size > MAX_FILE_SIZE) {
                    messages.push(
                        '"' + file.name + '" supera el máximo de 25 MB.'
                    );
                    continue;
                }

                var key = fileKey(file);
                if (known[key]) {
                    messages.push('"' + file.name + '" ya está seleccionada.');
                    continue;
                }

                files.push(file);
                known[key] = true;
                added += 1;
            }

            if (added > 0) {
                setOutputFiles(output, files);
                render();
            }

            if (messages.length) {
                setStatus(messages.join(' '), 'error');
            } else if (added > 0 && files.length >= maxFiles) {
                setStatus(
                    'Límite alcanzado: ' + maxFiles +
                    (maxFiles === 1 ? ' foto.' : ' fotos.'),
                    ''
                );
            } else if (added > 0) {
                setStatus('', '');
            }
        }

        function openNativeSource(sourceName) {
            var source = root.querySelector(
                '[data-photo-source="' + sourceName + '"]'
            );
            if (source) source.click();
            else output.click();
        }

        function openCamera() {
            var remaining = maxFiles - files.length;
            if (remaining <= 0) {
                setStatus('Ya seleccionaste el máximo de fotos.', 'error');
                return;
            }

            if (
                !cameraFallback &&
                window.IrritecCamera &&
                window.IrritecCamera.isSupported &&
                window.IrritecCamera.isSupported()
            ) {
                try {
                    window.IrritecCamera.open({
                        maxPhotos: remaining,
                        onCapture: function (file) {
                            addFiles([file]);
                        },
                        onClose: function () {
                            var nextFocus =
                                root.querySelector(
                                    '[data-photo-open]:not(:disabled)'
                                ) ||
                                root.querySelector('.photo-remove') ||
                                output;
                            if (nextFocus) nextFocus.focus();
                        },
                        onError: function () {
                            cameraFallback = true;
                            setStatus(
                                'No pudimos abrir la cámara integrada. ' +
                                'Toca "Tomar foto" de nuevo para usar la ' +
                                'cámara del teléfono.',
                                'error'
                            );
                        }
                    });
                } catch (error) {
                    cameraFallback = true;
                    setStatus(
                        'No pudimos abrir la cámara integrada. Usa la ' +
                        'cámara del teléfono.',
                        'error'
                    );
                }
                return;
            }

            openNativeSource('camera');
        }

        root.querySelectorAll('[data-photo-source]').forEach(function (source) {
            source.addEventListener('change', function () {
                addFiles(source.files);
                source.value = '';
            });
        });

        root.querySelectorAll('[data-photo-open]').forEach(function (button) {
            button.addEventListener('click', function () {
                if (button.disabled) return;
                if (button.dataset.photoOpen === 'camera') {
                    openCamera();
                } else {
                    openNativeSource(button.dataset.photoOpen);
                }
            });
        });

        output.addEventListener('change', function () {
            files = Array.prototype.slice.call(output.files || []);
            render();
        });

        render();
    }

    document.addEventListener('DOMContentLoaded', function () {
        if (typeof DataTransfer === 'undefined') {
            document.querySelectorAll('[data-photo-picker]').forEach(function (root) {
                root.querySelectorAll('[data-photo-open]').forEach(function (button) {
                    button.addEventListener('click', function () {
                        var source = root.querySelector(
                            '[data-photo-source="' + button.dataset.photoOpen + '"]'
                        );
                        if (source) source.click();
                        else root.querySelector('[data-photo-output]').click();
                    });
                });
            });
            return;
        }

        document.querySelectorAll('[data-photo-picker]').forEach(initPicker);
    });
}());
