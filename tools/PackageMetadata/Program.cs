using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection.Metadata;
using System.Reflection.PortableExecutable;
using System.Text.Json;

try
{
    if (args.Length != 2 || !int.TryParse(args[1], out int maximumMetadataBytes) || maximumMetadataBytes <= 0)
        return 1;
    using var file = File.OpenRead(args[0]);
    using var pe = new PEReader(file);
    if (!pe.HasMetadata) return 2;
    if (pe.PEHeaders.MetadataSize > maximumMetadataBytes) return 3;
    var metadata = pe.GetMetadataReader();
    if (!metadata.IsAssembly) return 2;
    var assembly = metadata.GetAssemblyDefinition();
    var assemblyReferences = metadata.AssemblyReferences.Select(metadata.GetAssemblyReference).ToArray();
    var references = assemblyReferences
        .Where(reference => metadata.GetString(reference.Name) == "MelonLoader")
        .Select(reference => reference.Version.ToString()).Distinct().ToArray();
    var requirements = new List<object>();
    var requiredMods = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
    var optionalMods = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
    var declaresMod = false;
    string modName = null;
    string modVersion = null;
    string modAuthor = null;
    var unsupportedRequirement = false;
    foreach (var handle in assembly.GetCustomAttributes())
    {
        var attribute = metadata.GetCustomAttribute(handle);
        if (attribute.Constructor.Kind != HandleKind.MemberReference) continue;
        var constructor = metadata.GetMemberReference((MemberReferenceHandle)attribute.Constructor);
        if (constructor.Parent.Kind != HandleKind.TypeReference) continue;
        var type = metadata.GetTypeReference((TypeReferenceHandle)constructor.Parent);
        if (metadata.GetString(type.Namespace) != "MelonLoader" ||
            type.ResolutionScope.Kind != HandleKind.AssemblyReference ||
            metadata.GetString(metadata.GetAssemblyReference((AssemblyReferenceHandle)type.ResolutionScope).Name) != "MelonLoader")
            continue;
        switch (metadata.GetString(type.Name))
        {
            case "MelonAdditionalDependenciesAttribute":
            case "MelonOptionalDependenciesAttribute":
                var dependencies = metadata.GetString(type.Name) == "MelonOptionalDependenciesAttribute"
                    ? optionalMods : requiredMods;
                var dependencyArguments = metadata.GetBlobReader(attribute.Value);
                if (dependencyArguments.ReadUInt16() != 1) throw new BadImageFormatException();
                int dependencyCount = dependencyArguments.ReadInt32();
                if (dependencyCount is < -1 or > 64) throw new BadImageFormatException();
                for (int i = 0; i < dependencyCount; i++)
                {
                    string dependency = dependencyArguments.ReadSerializedString();
                    if (!string.IsNullOrWhiteSpace(dependency) && dependency.Length <= 100)
                        dependencies.Add(dependency.Trim());
                }
                break;
            case "MelonInfoAttribute":
                declaresMod = true;
                var info = metadata.GetBlobReader(attribute.Value);
                if (info.ReadUInt16() != 1) throw new BadImageFormatException();
                info.ReadSerializedString();
                modName = info.ReadSerializedString();
                modVersion = info.ReadSerializedString();
                modAuthor = info.ReadSerializedString();
                break;
            case "VerifyLoaderBuildAttribute":
                unsupportedRequirement = true;
                break;
            case "VerifyLoaderVersionAttribute":
                var signature = metadata.GetBlobReader(constructor.Signature);
                var value = metadata.GetBlobReader(attribute.Value);
                var header = signature.ReadSignatureHeader();
                if (header.IsGeneric || value.ReadUInt16() != 1)
                    throw new BadImageFormatException("Unexpected loader attribute format.");
                int count = signature.ReadCompressedInteger();
                if (count is < 1 or > 5 || signature.ReadSignatureTypeCode() != SignatureTypeCode.Void)
                    throw new BadImageFormatException("Unexpected loader attribute parameters.");
                var arguments = new object[count];
                for (int i = 0; i < count; i++)
                    arguments[i] = signature.ReadSignatureTypeCode() switch
                    {
                        SignatureTypeCode.Int32 => value.ReadInt32(),
                        SignatureTypeCode.String => value.ReadSerializedString(),
                        SignatureTypeCode.Boolean => value.ReadBoolean(),
                        _ => throw new BadImageFormatException("Unsupported loader attribute argument.")
                    };
                string version = arguments[0] as string;
                if (version == null && count >= 3 && arguments[0] is int major && arguments[1] is int minor &&
                    arguments[2] is int patch && major >= 0 && minor >= 0 && patch >= 0)
                {
                    version = $"{major}.{minor}.{patch}";
                    if (count >= 4 && arguments[3] is string suffix && suffix.Length != 0)
                        version += "-" + suffix;
                    else if (count >= 4 && arguments[3] is int revision && revision >= 0)
                        version += "." + revision;
                }
                if (version == null || version.Length > 128 || value.ReadUInt16() != 0 ||
                    value.RemainingBytes != 0 || signature.RemainingBytes != 0)
                    throw new BadImageFormatException("Unsupported loader version restriction.");
                requirements.Add(new { version, kind = arguments[^1] is true ? "minimum" : "exact" });
                break;
        }
    }
    Console.WriteLine(JsonSerializer.Serialize(new
    {
        assembly = metadata.GetString(assembly.Name),
        assemblyVersion = assembly.Version.ToString(),
        declaresMod,
        modName,
        modVersion,
        modAuthor,
        references,
        assemblyReferences = assemblyReferences.Select(reference => metadata.GetString(reference.Name)).ToArray(),
        assemblyReferenceVersions = assemblyReferences
            .GroupBy(reference => metadata.GetString(reference.Name), StringComparer.OrdinalIgnoreCase)
            .ToDictionary(group => group.Key, group => group.Max(reference => reference.Version).ToString()),
        requiredMods,
        optionalMods,
        requirements,
        unsupportedRequirement
    }));
    return 0;
}
catch (Exception error) when (error is BadImageFormatException or InvalidOperationException or IOException or ArgumentException)
{
    return 2;
}
