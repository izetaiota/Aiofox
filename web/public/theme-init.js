// 在应用加载前定下主题，免得刷新时先闪一下亮的：
// 设置面板存的主题在 localStorage 的 sys-v{版本}-setting 里，没存过（或跟着系统）就看系统偏好。
// 单独一个文件而不是写在 index.html 里：界面带着 CSP，页面里不运行内联脚本。
;(function () {
  try {
    var dark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches
    for (var i = 0; i < localStorage.length; i++) {
      var key = localStorage.key(i)
      if (/^sys-v.*-setting$/.test(key)) {
        var mode = JSON.parse(localStorage.getItem(key)).systemThemeMode
        if (mode === 'dark') dark = true
        else if (mode === 'light') dark = false
      }
    }
    if (dark) document.documentElement.classList.add('dark')
  } catch (e) {
    /* 读不到就按亮的来，应用加载后自己会再定 */
  }
})()
