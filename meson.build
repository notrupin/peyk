project(
  'peyk',
  version: '0.1.0',
  meson_version: '>= 0.62.0',
  default_options: ['warning_level=2', 'werror=false'],
)

i18n = import('i18n')
gnome = import('gnome')

subdir('data')
subdir('src')
subdir('po')

pytest = find_program('pytest', required: false)
if pytest.found()
  test(
    'Pytest suite',
    pytest,
    args: ['-q'],
    workdir: meson.project_source_root(),
  )
endif

gnome.post_install(
  glib_compile_schemas: false,
  gtk_update_icon_cache: true,
  update_desktop_database: true,
)
