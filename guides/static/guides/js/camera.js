/**
 * IrritecCamera — cámara en vivo para Irritec Tracking.
 * Permite tomar varias fotos sin cerrar el modal y entrega cada captura al
 * selector de fotografías mediante un callback.
 */
(function () {
  'use strict';

  var MAX_CAPTURE_EDGE = 2560;
  var JPEG_QUALITY = 0.9;

  var stream = null;
  var options = null;
  var photoCount = 0;
  var maxPhotos = 1;
  var requestId = 0;
  var capturing = false;
  var objectUrls = [];
  var previousBodyOverflow = '';
  var lastFocused = null;

  function getModal() {
    return document.getElementById('irritecCameraModal');
  }

  function buildModal() {
    if (getModal()) return;

    var modal = document.createElement('div');
    modal.id = 'irritecCameraModal';
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.setAttribute('aria-label', 'Cámara');
    modal.style.cssText = [
      'display:none',
      'position:fixed',
      'top:0',
      'left:0',
      'right:0',
      'bottom:0',
      'background:#000',
      'z-index:99999',
      'flex-direction:column',
      '-webkit-overflow-scrolling:touch'
    ].join(';');

    modal.innerHTML =
      '<div id="irCamViewport" style="flex:1;position:relative;overflow:hidden;">' +
        '<video id="irCamVideo" autoplay playsinline muted ' +
               'style="width:100%;height:100%;object-fit:cover;display:block;background:#000;"></video>' +
        '<div id="irCamFlash" style="position:absolute;inset:0;background:#fff;' +
             'opacity:0;pointer-events:none;transition:opacity 0.12s;"></div>' +
        '<div id="irCamThumbs" aria-hidden="true" ' +
             'style="position:absolute;bottom:10px;left:10px;display:flex;gap:6px;' +
                    'flex-wrap:wrap;max-width:80%;"></div>' +
        '<div id="irCamMessage" role="status" aria-live="polite" ' +
             'style="display:none;position:absolute;top:calc(14px + env(safe-area-inset-top, 0px));' +
                    'left:50%;transform:translateX(-50%);max-width:82%;padding:9px 13px;' +
                    'border-radius:8px;background:rgba(0,0,0,0.72);color:#fff;' +
                    'font-size:14px;line-height:1.35;text-align:center;"></div>' +
      '</div>' +
      '<div style="background:#111;padding:18px 20px;' +
                  'padding-bottom:calc(18px + env(safe-area-inset-bottom, 0px));' +
                  'display:flex;align-items:center;justify-content:space-between;gap:14px;">' +
        '<button id="irCamClose" type="button" ' +
                'style="flex:1;min-height:48px;padding:13px 8px;' +
                       'background:var(--color-primary-strong,#2d7a35);color:#fff;border:none;' +
                       'border-radius:10px;font-size:15px;font-weight:700;cursor:pointer;">' +
          'Listo' +
        '</button>' +
        '<button id="irCamCapture" type="button" aria-label="Tomar foto" ' +
                'style="width:72px;height:72px;border-radius:50%;background:#fff;' +
                       'border:5px solid var(--color-primary-strong,#2d7a35);font-size:28px;' +
                       'cursor:pointer;flex-shrink:0;display:flex;align-items:center;' +
                       'justify-content:center;padding:0;">' +
          '&#128247;' +
        '</button>' +
        '<div id="irCamCount" role="status" aria-live="polite" ' +
             'style="flex:1;text-align:right;color:#aaa;font-size:14px;font-weight:600;">' +
          '0 de 1' +
        '</div>' +
      '</div>';

    document.body.appendChild(modal);

    document.getElementById('irCamClose').addEventListener('click', close);
    document.getElementById('irCamCapture').addEventListener('click', capture);
    document.addEventListener('keydown', onKeydown);
  }

  function setMessage(text, isError) {
    var message = document.getElementById('irCamMessage');
    if (!message) return;
    message.textContent = text || '';
    message.style.display = text ? 'block' : 'none';
    message.style.color = isError ? '#ffb4b4' : '#fff';
  }

  function updateCount() {
    var count = document.getElementById('irCamCount');
    var captureButton = document.getElementById('irCamCapture');
    var limitReached = photoCount >= maxPhotos;

    if (count) count.textContent = photoCount + ' de ' + maxPhotos;
    if (captureButton) {
      captureButton.disabled = limitReached || capturing;
      captureButton.setAttribute(
        'aria-disabled',
        limitReached || capturing ? 'true' : 'false'
      );
      captureButton.style.opacity = limitReached ? '0.45' : '1';
    }
    if (limitReached) {
      setMessage('Límite alcanzado. Toca "Listo" para continuar.', false);
    }
  }

  function addThumb(blob) {
    var thumbs = document.getElementById('irCamThumbs');
    if (!thumbs) return;

    var url = URL.createObjectURL(blob);
    objectUrls.push(url);

    var thumb = document.createElement('img');
    thumb.src = url;
    thumb.alt = 'Foto ' + photoCount;
    thumb.style.cssText =
      'width:52px;height:52px;object-fit:cover;border-radius:6px;' +
      'border:2px solid var(--color-primary-strong,#2d7a35);';
    thumbs.appendChild(thumb);
  }

  function flash() {
    var el = document.getElementById('irCamFlash');
    if (!el) return;
    el.style.opacity = '0.75';
    window.setTimeout(function () { el.style.opacity = '0'; }, 130);
  }

  function resetUI() {
    var thumbs = document.getElementById('irCamThumbs');
    objectUrls.forEach(function (url) { URL.revokeObjectURL(url); });
    objectUrls = [];
    if (thumbs) thumbs.innerHTML = '';
    capturing = false;
    photoCount = 0;
    setMessage('', false);
    updateCount();
  }

  function showModal() {
    var modal = getModal();
    if (!modal) return;
    previousBodyOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    modal.style.display = 'flex';
    var closeButton = document.getElementById('irCamClose');
    if (closeButton) closeButton.focus();
  }

  function hideModal() {
    var modal = getModal();
    if (modal) modal.style.display = 'none';
    document.body.style.overflow = previousBodyOverflow || '';
    previousBodyOverflow = '';
    var video = document.getElementById('irCamVideo');
    if (video) video.srcObject = null;
  }

  function stopStream() {
    if (stream) {
      stream.getTracks().forEach(function (track) { track.stop(); });
      stream = null;
    }
  }

  function restoreFocus() {
    if (lastFocused && typeof lastFocused.focus === 'function') {
      lastFocused.focus();
    }
    lastFocused = null;
  }

  function finishWithError(error) {
    var callback = options && options.onError;
    var payload = {
      name: (error && error.name) || 'CameraError',
      message: (error && error.message) || 'No se pudo abrir la cámara.'
    };

    requestId += 1;
    options = null;
    stopStream();
    hideModal();
    setMessage('', false);
    restoreFocus();

    if (typeof callback === 'function') callback(payload);
  }

  function open(opts) {
    if (typeof opts === 'function') opts = { onCapture: opts };

    var modal = getModal();
    if (modal && modal.style.display === 'flex') return;

    options = opts || {};
    maxPhotos = Number(options.maxPhotos);
    if (!isFinite(maxPhotos) || maxPhotos < 1) maxPhotos = 1;

    lastFocused = document.activeElement;
    requestId += 1;
    var currentRequest = requestId;

    buildModal();
    resetUI();
    showModal();
    setMessage('Solicitando permiso para usar la cámara…', false);

    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      finishWithError({
        name: 'NotSupportedError',
        message: 'Este navegador no permite abrir la cámara integrada.'
      });
      return;
    }

    var constraints = {
      video: {
        facingMode: { ideal: 'environment' },
        width: { ideal: 2560 },
        height: { ideal: 1440 }
      },
      audio: false
    };

    navigator.mediaDevices.getUserMedia(constraints)
      .catch(function (error) {
        if (error && error.name === 'OverconstrainedError') {
          return navigator.mediaDevices.getUserMedia({
            video: { facingMode: { ideal: 'environment' } },
            audio: false
          });
        }
        throw error;
      })
      .then(function (newStream) {
        if (currentRequest !== requestId || !options) {
          newStream.getTracks().forEach(function (track) { track.stop(); });
          return;
        }

        stream = newStream;
        var video = document.getElementById('irCamVideo');
        if (video) {
          video.srcObject = stream;
          var playPromise = video.play();
          if (playPromise && playPromise.catch) {
            playPromise.catch(function () {});
          }
        }
        setMessage('', false);
        updateCount();
        var captureButton = document.getElementById('irCamCapture');
        if (captureButton && !captureButton.disabled) captureButton.focus();
      })
      .catch(function (error) {
        if (currentRequest !== requestId) return;
        console.warn(
          '[IrritecCamera] getUserMedia falló:',
          error && error.name,
          error && error.message
        );
        finishWithError(error);
      });
  }

  function capture() {
    if (!stream || capturing || photoCount >= maxPhotos) return;

    var video = document.getElementById('irCamVideo');
    if (!video || !video.videoWidth || !video.videoHeight) {
      setMessage('La cámara aún se está iniciando. Espera un momento.', false);
      return;
    }

    capturing = true;
    var captureRequest = requestId;
    updateCount();
    setMessage('Procesando foto…', false);

    var scale = Math.min(
      1,
      MAX_CAPTURE_EDGE / Math.max(video.videoWidth, video.videoHeight)
    );
    var canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
    canvas.height = Math.max(1, Math.round(video.videoHeight * scale));

    var context = canvas.getContext('2d');
    if (!context) {
      capturing = false;
      updateCount();
      setMessage('No se pudo preparar la cámara. Intenta nuevamente.', true);
      return;
    }

    context.drawImage(video, 0, 0, canvas.width, canvas.height);
    flash();

    try {
      canvas.toBlob(function (blob) {
        if (captureRequest !== requestId) return;
        capturing = false;

        if (!blob) {
          updateCount();
          setMessage('No se pudo capturar la foto. Intenta nuevamente.', true);
          return;
        }

        photoCount += 1;
        addThumb(blob);

        var file = new File(
          [blob],
          'foto_' + Date.now() + '.jpg',
          { type: 'image/jpeg', lastModified: Date.now() }
        );

        updateCount();
        if (photoCount < maxPhotos) setMessage('', false);

        if (options && typeof options.onCapture === 'function') {
          try {
            options.onCapture(file, photoCount);
          } catch (callbackError) {
            console.error('[IrritecCamera] Error en onCapture:', callbackError);
          }
        }
      }, 'image/jpeg', JPEG_QUALITY);
    } catch (error) {
      capturing = false;
      updateCount();
      setMessage('No se pudo capturar la foto. Intenta nuevamente.', true);
      console.error('[IrritecCamera] Error capturando foto:', error);
    }
  }

  function close() {
    var modal = getModal();
    if (!modal || modal.style.display === 'none') return;

    var closeCallback = options && options.onClose;
    var closedAfter = photoCount;

    requestId += 1;
    options = null;
    stopStream();
    hideModal();
    resetUI();
    setMessage('', false);
    restoreFocus();

    if (typeof closeCallback === 'function') closeCallback(closedAfter);
  }

  function onKeydown(event) {
    var modal = getModal();
    if (!modal || modal.style.display === 'none') return;

    if (event.key === 'Escape') {
      event.preventDefault();
      close();
      return;
    }

    if (event.key !== 'Tab') return;

    var focusable = [
      document.getElementById('irCamClose'),
      document.getElementById('irCamCapture')
    ].filter(function (element) {
      return element && !element.disabled;
    });
    if (focusable.length === 0) return;

    var first = focusable[0];
    var last = focusable[focusable.length - 1];

    if (!modal.contains(document.activeElement)) {
      event.preventDefault();
      first.focus();
    } else if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  document.addEventListener('visibilitychange', function () {
    if (document.hidden && stream) close();
  });

  window.addEventListener('pagehide', function () {
    requestId += 1;
    stopStream();
  });

  window.IrritecCamera = {
    open: open,
    close: close,
    capture: capture,
    isSupported: function () {
      return !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
    }
  };
}());
