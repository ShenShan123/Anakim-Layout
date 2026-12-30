# The caller clears prior outputs and checks each pair of files independently.
require "json"
macro = RBA::Macro.new($deck)
JSON.parse(File.read($manifest)).each do |files|
  $input, $sch, $db, $ext = files
  raise "LVS failed for #{$input}" unless macro.run == 0
end
