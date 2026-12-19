desktop_file = i18n.merge_file(
  input: 'applications/io.github.notrupin.Peyk.desktop.in',
  output: 'io.github.notrupin.Peyk.desktop',
  type: 'desktop',
  po_dir: '../po',
  install: true,
  install_dir: get_option('datadir') / 'applications',
)

desktop_utils = find_program('desktop-file-validate', required: false)
if desktop_utils.found()
  test('Validate desktop file', desktop_utils, args: [desktop_file])
endif

appstream_file = i18n.merge_file(
  input: 'metainfo/io.github.notrupin.Peyk.metainfo.xml.in',
  output: 'io.github.notrupin.Peyk.metainfo.xml',
  po_dir: '../po',
  install: true,
  install_dir: get_option('datadir') / 'metainfo',
)

appstreamcli = find_program('appstreamcli', required: false, disabler: true)
test(
  'Validate appstream file',
  appstreamcli,
  args: ['validate', '--no-net', '--explain', appstream_file],
)

gnome.compile_resources(
  'peyk',
  'peyk.gresource.xml',
  dependencies: [appstream_file],
  gresource_bundle: true,
  install: true,
  install_dir: get_option('datadir') / meson.project_name(),
)

conf = configuration_data()
conf.set('bindir', get_option('prefix') / get_option('bindir'))

configure_file(
  input: 'dbus-1/services/io.github.notrupin.Peyk.service.in',
  output: 'io.github.notrupin.Peyk.service',
  configuration: conf,
  install: true,
  install_dir: get_option('datadir') / 'dbus-1' / 'services',
)

subdir('icons')
