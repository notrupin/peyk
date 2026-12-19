pkgdatadir = get_option('prefix') / get_option('datadir') / meson.project_name()
moduledir = pkgdatadir / 'peyk'
python = import('python')

conf = configuration_data()
conf.set('PYTHON', python.find_installation('python3').full_path())
conf.set('VERSION', meson.project_version())
conf.set('localedir', get_option('prefix') / get_option('localedir'))
conf.set('pkgdatadir', pkgdatadir)

configure_file(
  input: 'peyk.in',
  output: 'peyk',
  configuration: conf,
  install: true,
  install_dir: get_option('bindir'),
  install_mode: 'r-xr-xr-x',
)

peyk_sources = [
  '__init__.py',
  '__main__.py',
  'app.py',
  'client.py',
  'crypto.py',
  'formatting.py',
  'i18n.py',
  'jalali.py',
  'media_meta.py',
  'models.py',
  'notifications.py',
  'resources.py',
  'socket_client.py',
  'storage.py',
]

peyk_ui_sources = [
  'ui/__init__.py',
  'ui/chat_profile_dialog.py',
  'ui/chat_row.py',
  'ui/chat_sync.py',
  'ui/chat_timeline.py',
  'ui/composer_media.py',
  'ui/feature_dialogs.py',
  'ui/helpers.py',
  'ui/login_view.py',
  'ui/main_window.py',
  'ui/media_viewer.py',
  'ui/message_actions.py',
  'ui/message_row.py',
  'ui/poll_dialogs.py',
  'ui/profile_dialog.py',
]

install_data(peyk_sources, install_dir: moduledir, install_tag: 'python-runtime')
install_data(peyk_ui_sources, install_dir: moduledir / 'ui', install_tag: 'python-runtime')
