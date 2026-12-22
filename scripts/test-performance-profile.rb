require 'tmpdir'
require 'yaml'
require 'digest'
require 'rbconfig'

script = File.expand_path('prepare-performance.rb', __dir__)
Dir.mktmpdir('hg-profile-test-') do |root|
  [false, true].each do |v8|
    providers = [{'name' => 'eligible', 'models' => [{'name' => 'model', 'alias' => 'alias'}]},
                 {'name' => 'explicit', 'connection-pool' => {'enabled' => false}}]
    input = File.join(root, "input-#{v8}.yaml")
    config = v8 ? {'config-version' => 8, 'api-keys' => {'openai-compatibility' => providers}, 'oauth' => {'auth-dir' => '/not-to-be-used'}} : {'openai-compatibility' => providers, 'auth-dir' => '/not-to-be-used'}
    File.write(input, YAML.dump(config))
    before = Digest::SHA256.file(input).hexdigest
    output = File.join(root, "candidate-#{v8}")
    raise 'prepare failed' unless system(RbConfig.ruby, script, input, output, '--lean')
    raise 'input changed' unless Digest::SHA256.file(input).hexdigest == before
    result = YAML.safe_load(File.read(File.join(output, 'config.yaml')))
    entries = v8 ? result.dig('api-keys', 'openai-compatibility') : result['openai-compatibility']
    raise 'pool missing' unless entries[0].dig('connection-pool', 'max-idle-conns-per-host') == 8
    raise 'explicit disable overwritten' unless entries[1].dig('connection-pool', 'enabled') == false
    raise 'models changed' unless entries[0]['models'] == providers[0]['models']
    auth = v8 ? result.dig('oauth', 'auth-dir') : result['auth-dir']
    raise 'auth not isolated' unless auth.start_with?(output + '/')
    raise 'unsafe permissions' unless File.stat(File.join(output, 'config.yaml')).mode & 0777 == 0600
    raise 'unexpected account copy' if Dir.exist?(auth)
  end
end
puts 'PASS: legacy/v8, source integrity, explicit overrides, model preservation, credential isolation.'
