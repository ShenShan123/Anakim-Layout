# One independent instance of the packaged LVS deck per block. Never let a
# database or extracted netlist left by the previous case count as a pass.
require "json"
macro = RBA::Macro.new($deck)
JSON.parse(File.read($manifest)).each do |files|
  $input, $sch, $db, $ext = files
  [$db, $ext].each { |f| File.delete(f) if File.exist?(f) }
  raise "LVS failed for #{$input}" unless macro.run == 0
  [$db, $ext].each { |f| raise "Missing #{f} for #{$input}" unless File.size?(f) }
end
