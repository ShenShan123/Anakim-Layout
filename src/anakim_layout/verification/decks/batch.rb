# One independent instance of the packaged LVS deck per block. Never let a
# database or extracted netlist left by the previous case count as a pass.
macro = RBA::Macro.new($deck)
File.readlines($manifest, chomp: true).each do |stem|
  $input, $sch = stem + ".gds", stem + ".cir"
  [$db, $ext].each { |f| File.delete(f) if File.exist?(f) }
  raise "LVS failed for #{stem}" unless macro.run == 0
  [$db, $ext].each { |f| raise "Missing #{f} for #{stem}" unless File.size?(f) }
end
