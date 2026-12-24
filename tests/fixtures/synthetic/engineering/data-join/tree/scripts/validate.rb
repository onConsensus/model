ALLOWED = File.read("_data/sections.yml")
Dir.glob('_posts/*.md') { |path| puts path }
