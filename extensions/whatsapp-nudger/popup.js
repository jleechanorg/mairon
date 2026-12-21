'use strict';

(() => {
  const ver = document.getElementById('ver');
  if (ver && typeof chrome !== 'undefined' && chrome.runtime && chrome.runtime.getManifest) {
    ver.textContent = 'v' + chrome.runtime.getManifest().version;
  }
  if (typeof NudgeMode !== 'undefined' && NudgeMode) NudgeMode.attachPopup({ skipUrlPrefill: true });
})();
