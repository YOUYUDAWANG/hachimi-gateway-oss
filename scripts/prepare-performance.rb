#!/usr/bin/env ruby
# Produce an isolated performance candidate; never overwrite the input config.
require 'yaml'
require 'fileutils'
require 'securerandom'

abort 'Usage: ruby scripts/prepare-performance.rb INPUT NEW_DIRECTORY [--lean]' unless [2, 3].include?(ARGV.length)
input, destination, option = ARGV
abort 'Unknown option' unless option.nil? || option == '--lean'
destination = File.expand_path(destination)
abort 'Destination already exists' if File.exist?(destination)
config = YAML.safe_load(File.read(input), permitted_classes: [], permitted_symbols: [], aliases: false)
abort 'Expected config mapping' unless config.is_a?(Hash)
v8 = config['config-version'] == 8 || config.key?('server')
providers = v8 ? config.dig('api-keys', 'openai-compatibility') : config['openai-compatibility']
changed = 0
Array(providers).each do |provider|
  next unless provider.is_a?(Hash)
  # An operator's explicit pool choice always wins, including explicit disable.
  next if provider.key?('connection-pool')
  provider['connection-pool'] = {'enabled' => true, 'idle-conn-timeout' => '90s', 'max-idle-conns-per-host' => 8}
  changed += 1
end
FileUtils.mkdir_p(destination, mode: 0700)
File.chmod(0700, destination)
key = SecureRandom.hex(32)
if v8
  config['server'] ||= {}
  config['server']['host'] = '127.0.0.1'
  config['server']['port'] = 28317
  config['server']['discovery'] = {'enabled' => false}
  config['server']['commercial-mode'] = true if option == '--lean'
  config['oauth'] ||= {}
  config['oauth']['auth-dir'] = File.join(destination, 'auths')
  config['access'] = {'api-keys' => [key]}
  config['management'] = {'allow-remote' => false, 'secret-key' => '', 'disable-control-panel' => true}
else
  config['host'] = '127.0.0.1'
  config['port'] = 28317
  config['discovery'] = {'enabled' => false}
  config['commercial-mode'] = true if option == '--lean'
  config['auth-dir'] = File.join(destination, 'auths')
  config['api-keys'] = [key]
  config['remote-management'] = {'allow-remote' => false, 'secret-key' => '', 'disable-control-panel' => true}
end
File.write(File.join(destination, 'config.yaml'), YAML.dump(config), perm: 0600)
File.write(File.join(destination, 'client-key'), key, perm: 0600)
puts "Prepared #{changed} pool candidate(s); original config unchanged."
puts 'Contains source API keys if present. OAuth credentials were NOT copied. Do not commit or start automatically.'
puts 'Lean mode disables request/error body capture; regular service logs remain.' if option == '--lean'
